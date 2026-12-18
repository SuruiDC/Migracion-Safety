"""Llamadas a Claude: extracción JSON por sección y OCR de imágenes / PDF escaneados.

Reemplaza a los nodos "AWS Bedrock Chat Model" (Llama 4 Maverick + fallback Qwen, Haiku 4.5 para imágenes).

Variables de entorno:
    EXTRACCION_LLM_PROVIDER   anthropic (defecto) | bedrock | claude-cli (pruebas con la sesión local de Claude Code)
    EXTRACCION_LLM_MODEL      defecto claude-haiku-5-5 (Bedrock: anthropic.claude-haiku-5-5)
    EXTRACCION_LLM_FALLBACK   modelo de respaldo si la respuesta no es JSON válido, se corta o se rechaza
                         (ej. claude-sonnet-5-5). Vacío = sin respaldo.
    EXTRACCION_LLM_EFFORT     low (defecto) | medium | high
    AWS_REGION           solo con provider bedrock
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass, field
from types import SimpleNamespace

import anthropic

PROVEEDOR = os.getenv("EXTRACCION_LLM_PROVIDER", "anthropic")
MODELO = os.getenv("EXTRACCION_LLM_MODEL") or {"bedrock": "anthropic.claude-haiku-5-5", "claude-cli": "haiku"}.get(PROVEEDOR, "claude-haiku-5-5")
MODELO_RESPALDO = os.getenv("EXTRACCION_LLM_FALLBACK", "")
EFFORT = os.getenv("EXTRACCION_LLM_EFFORT", "low")
MAX_TOKENS = 32000

class ErrorLLM(Exception):
    pass


@dataclass
class Uso:
    """Tokens acumulados de todas las llamadas de un documento."""
    entrada: int = 0
    cache_escritura: int = 0
    cache_lectura: int = 0
    salida: int = 0
    llamadas: int = 0
    costo_usd: float = 0.0  # solo lo informa claude-cli
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def sumar(self, u) -> None:
        with self._lock:
            self.entrada += u.input_tokens or 0
            self.cache_escritura += getattr(u, "cache_creation_input_tokens", 0) or 0
            self.cache_lectura += getattr(u, "cache_read_input_tokens", 0) or 0
            self.salida += u.output_tokens or 0
            self.llamadas += 1

    def absorber(self, otro: "Uso") -> None:
        """Suma al total el consumo de otra cuenta (p. ej. la de una sección)."""
        with self._lock:
            for k in ("entrada", "cache_escritura", "cache_lectura", "salida", "llamadas", "costo_usd"):
                setattr(self, k, getattr(self, k) + getattr(otro, k))

    def como_dict(self) -> dict:
        d = {k: getattr(self, k) for k in ("llamadas", "entrada", "cache_escritura", "cache_lectura", "salida")}
        if self.costo_usd:
            d["costo_usd"] = round(self.costo_usd, 5)
        return d


def crear_cliente():
    if PROVEEDOR == "claude-cli":
        return None
    if PROVEEDOR == "bedrock":
        return anthropic.AnthropicBedrockMantle(aws_region=os.environ["AWS_REGION"])
    return anthropic.Anthropic()  # ANTHROPIC_API_KEY o perfil de `ant auth login`


def _llamar_cli(modelo: str, mensajes: list, uso: Uso, sistema: str | list):
    """Solo para pruebas: usa la sesión de Claude Code de esta máquina (`claude -p`) en vez de una API key.
    Sin herramientas, sin CLAUDE.md ni memoria (--safe-mode), sin guardar la sesión."""
    texto_sistema = sistema if isinstance(sistema, str) else "\n\n".join(b["text"] for b in sistema)
    if any(not isinstance(m["content"], str) for m in mensajes):
        raise ErrorLLM("El proveedor claude-cli no soporta imágenes ni PDF (OCR); usa anthropic o bedrock")
    if len(mensajes) == 1:
        entrada = mensajes[0]["content"]
    else:  # reintento: se manda la conversación como transcripción
        entrada = "\n\n".join(f"[{m['role'].upper()}]\n{m['content']}" for m in mensajes)
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as f:
        f.write(texto_sistema)
    try:
        r = subprocess.run(
            [shutil.which("claude") or "claude", "-p", "--model", modelo, "--tools", "", "--safe-mode",
             "--no-session-persistence", "--output-format", "json", "--system-prompt-file", f.name],
            input=entrada, capture_output=True, text=True, encoding="utf-8", timeout=600,
        )
    finally:
        os.unlink(f.name)
    if r.returncode != 0:
        raise ErrorLLM(f"claude -p falló ({r.returncode}): {(r.stderr or r.stdout)[:500]}")
    datos = json.loads(r.stdout)
    u = datos.get("usage") or {}
    uso.sumar(SimpleNamespace(input_tokens=u.get("input_tokens"), output_tokens=u.get("output_tokens"),
                              cache_creation_input_tokens=u.get("cache_creation_input_tokens"),
                              cache_read_input_tokens=u.get("cache_read_input_tokens")))
    with uso._lock:
        uso.costo_usd += datos.get("total_cost_usd") or 0
    return datos.get("stop_reason") or "end_turn", datos.get("result") or "", mensajes


def _llamar(cliente, modelo: str, contenido: list | str, uso: Uso, historial: list | None, sistema: str | list):
    mensajes = (historial or []) + [{"role": "user", "content": contenido}]
    if PROVEEDOR == "claude-cli":
        return _llamar_cli(modelo, mensajes, uso, sistema)
    with cliente.messages.stream(
        model=modelo,
        max_tokens=MAX_TOKENS,
        system=sistema,
        output_config={"effort": EFFORT},
        messages=mensajes,
    ) as stream:
        respuesta = stream.get_final_message()
    uso.sumar(respuesta.usage)
    texto = "".join(b.text for b in respuesta.content if b.type == "text")
    return respuesta.stop_reason, texto, mensajes


def parsear_json(texto: str):
    limpio = re.sub(r"^```(?:json)?\s*|\s*```$", "", texto.strip(), flags=re.I).strip()
    try:
        return json.loads(limpio)
    except json.JSONDecodeError:
        inicio = min((i for i in (limpio.find("{"), limpio.find("[")) if i >= 0), default=-1)
        if inicio < 0:
            raise
        return json.JSONDecoder().raw_decode(limpio[inicio:])[0]


def extraer_json(cliente, documento: str, instrucciones: str, campos, notas: str, uso: Uso):
    """Una sección = una llamada, con la misma forma que el flujo n8n: el prompt de la sección va en
    system (con caché, así se reutiliza entre documentos procesados seguidos) y el documento en el
    mensaje del usuario. Medido con los ejemplos: el documento pesa ~2-5K tokens y el prompt 3-8K."""
    sistema = [{"type": "text", "text": instrucciones, "cache_control": {"type": "ephemeral"}}]
    contenido = (
        f"TEXT EXTRACTION: \n\n{documento}\n\n---\n\n"
        f"PREFERRED FIELDS:\n\n{json.dumps(campos, ensure_ascii=False)}\n\n---\n\n"
        f"USER ADITIONAL NOTES:\n\n{notas or ''}"
    )
    errores = []
    for modelo in [MODELO] + ([MODELO_RESPALDO] if MODELO_RESPALDO else []):
        motivo, texto, mensajes = _llamar(cliente, modelo, contenido, uso, None, sistema)
        if motivo == "end_turn":
            try:
                return parsear_json(texto)
            except json.JSONDecodeError as e:
                # Un reintento en la misma conversación, diciéndole qué falló.
                historial = mensajes + [{"role": "assistant", "content": texto}]
                motivo, texto, _ = _llamar(
                    cliente, modelo, f"That was not valid JSON ({e}). Answer again with only the JSON object.", uso, historial, sistema)
                if motivo == "end_turn":
                    try:
                        return parsear_json(texto)
                    except json.JSONDecodeError as e2:
                        errores.append(f"{modelo}: JSON inválido ({e2}): {texto[:300]}")
                        continue
        errores.append(f"{modelo}: stop_reason={motivo}")
    raise ErrorLLM("; ".join(errores))


def transcribir(cliente, datos: bytes, mime: str, instrucciones_ocr: str, uso: Uso) -> str:
    """OCR de una imagen o de un PDF escaneado (rama 'Extract from image')."""
    b64 = base64.standard_b64encode(datos).decode()
    bloque = (
        {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": b64}}
        if mime == "application/pdf"
        else {"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}}
    )
    motivo, texto, _ = _llamar(cliente, MODELO, [bloque, {"type": "text", "text": "Extract the content."}], uso,
                               None, instrucciones_ocr)
    if motivo != "end_turn":
        raise ErrorLLM(f"OCR terminó con stop_reason={motivo}")
    return texto.strip()
