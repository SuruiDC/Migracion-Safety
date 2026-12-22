"""Registro de informes procesados en MongoDB: un documento por informe.

    { "_id": "3f9c2a6e-5b1d-4c47-9e0a-2d8f7c1b4a90",                      <- UUID generado al registrarlo
      "nombre": "OPEN SOUND LATAM COLOMBIA SAS.doc",
      "ruta": "EC MEXICO - Ago26/OPEN SOUND LATAM COLOMBIA SAS.doc",       <- mismo valor que INFORME.UrlDocumento
      "hash": "9b1e…",                                                     <- SHA-256 del contenido del archivo
      "estado": "procesando" | "procesado" | "parcial" | "error",
      "lote": 1 }

El informe se reconoce por el hash de su contenido, no por el nombre: dos archivos con el mismo nombre y
distinto contenido son dos registros; el mismo archivo movido o renombrado sigue siendo el mismo registro.

Variables de entorno:
    EXTRACCION_MONGO_URI         cadena de conexión del cluster. Vacía = no se registra nada.
    EXTRACCION_MONGO_DB          base de datos (defecto: migracion_safety)
    EXTRACCION_MONGO_COLECCION   colección (defecto: informes)
    EXTRACCION_LOTE              lote de quien ejecuta: 1, 2 o 3
"""
from __future__ import annotations

import hashlib
import os
import uuid

PROCESANDO, PROCESADO, PARCIAL, ERROR = "procesando", "procesado", "parcial", "error"


class ErrorRegistro(Exception):
    pass


def huella(datos: bytes) -> str:
    return hashlib.sha256(datos).hexdigest()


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
        # sparse: los registros del formato anterior (sin hash) no estorban al índice
        self.coleccion.create_index("hash", unique=True, sparse=True)

    @property
    def activo(self) -> bool:
        return self.coleccion is not None

    def buscar(self, hash_: str, ruta: str) -> dict | None:
        """Registro del archivo, o None si nunca se registró. Convierte al vuelo los del formato anterior
        (_id = ruta, sin hash) a UUID + hash, conservando su estado."""
        if not self.activo:
            return None
        doc = self.coleccion.find_one({"hash": hash_})
        if doc:
            return doc
        viejo = self.coleccion.find_one({"_id": ruta, "hash": {"$exists": False}})
        if not viejo:
            return None
        nuevo = {**viejo, "_id": str(uuid.uuid4()), "ruta": ruta, "hash": hash_}
        self.coleccion.insert_one(nuevo)
        self.coleccion.delete_one({"_id": ruta})
        return nuevo

    def marcar(self, doc: dict | None, nombre: str, ruta: str, hash_: str, estado: str) -> dict | None:
        """Crea el registro (con UUID) si no existe y actualiza su estado. Devuelve el registro."""
        if not self.activo:
            return None
        id_ = doc["_id"] if doc else str(uuid.uuid4())
        campos = {"nombre": nombre, "ruta": ruta, "hash": hash_, "estado": estado, "lote": self.lote}
        self.coleccion.update_one({"_id": id_}, {"$set": campos}, upsert=True)
        return {"_id": id_, **campos}
