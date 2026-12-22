"""Registro de informes procesados en MongoDB: un documento por informe.

    { "_id": "EC MEXICO - Ago26/OPEN SOUND LATAM COLOMBIA SAS.doc",   <- mismo valor que INFORME.UrlDocumento
      "nombre": "OPEN SOUND LATAM COLOMBIA SAS.doc",
      "estado": "procesando" | "procesado" | "parcial" | "error",
      "lote": 1 }

Variables de entorno:
    EXTRACCION_MONGO_URI         cadena de conexión del cluster. Vacía = no se registra nada.
    EXTRACCION_MONGO_DB          base de datos (defecto: migracion_safety)
    EXTRACCION_MONGO_COLECCION   colección (defecto: informes)
    EXTRACCION_LOTE              lote de quien ejecuta: 1, 2 o 3
"""
from __future__ import annotations

import os

PROCESANDO, PROCESADO, PARCIAL, ERROR = "procesando", "procesado", "parcial", "error"


class ErrorRegistro(Exception):
    pass


class Registro:
    def __init__(self):
        self.coleccion = None
        uri = os.getenv("EXTRACCION_MONGO_URI", "").strip()
        if not uri:
            return
        lote = os.getenv("EXTRACCION_LOTE", "").strip()
        if lote not in ("1", "2", "3"):
            raise ErrorRegistro(f"EXTRACCION_LOTE debe ser 1, 2 o 3 (está en {lote!r})")
        self.lote = int(lote)
        from pymongo import MongoClient  # solo se importa si se usa el registro
        try:  # con mongodb+srv:// el DNS se resuelve ya en el constructor
            cliente = MongoClient(uri, serverSelectionTimeoutMS=10000, appname="migracion-safety")
            cliente.admin.command("ping")
        except Exception as e:
            raise ErrorRegistro(f"No se pudo conectar a MongoDB: {e}") from e
        db = cliente[os.getenv("EXTRACCION_MONGO_DB", "").strip() or "migracion_safety"]
        self.coleccion = db[os.getenv("EXTRACCION_MONGO_COLECCION", "").strip() or "informes"]

    @property
    def activo(self) -> bool:
        return self.coleccion is not None

    def estado(self, origen: str) -> str | None:
        if not self.activo:
            return None
        doc = self.coleccion.find_one({"_id": origen}, {"estado": 1})
        return doc["estado"] if doc else None

    def marcar(self, origen: str, nombre: str, estado: str) -> None:
        if self.activo:
            self.coleccion.update_one({"_id": origen},
                                      {"$set": {"nombre": nombre, "estado": estado, "lote": self.lote}}, upsert=True)
