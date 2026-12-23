"""Acceso a la versión publicada: app autenticadora (Google Authenticator) o passkeys (Face ID), y sesiones.

- No hay contraseñas. Cada dispositivo registra una passkey; la clave privada nunca sale del teléfono.
- Se exige verificación del usuario (Face ID / huella / PIN): tener el teléfono desbloqueado no alcanza.
- El PRIMER dispositivo se registra con una clave de alta (variable CLARITA_ENROLL_KEY). Una vez que hay un
  dispositivo, agregar otro exige estar con sesión iniciada.
- Las sesiones se guardan hasheadas en la base: se pueden revocar todas juntas (botón de pánico).
- Intentos fallidos limitados por origen y en total.
"""
from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone

from clarita import totp
from webauthn import (
    base64url_to_bytes,
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import bytes_to_base64url
from webauthn.helpers.structs import (
    AttestationConveyancePreference,
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

MINUTOS_DESAFIO = 5
HORAS_SESION = 12
MINUTOS_INACTIVIDAD = 120
MAX_FALLOS_ORIGEN = 5
MAX_FALLOS_TOTAL = 20
MAX_FALLOS_TOTP_HORA = 10   # con 6 dígitos hay que ser más estricto: tope de errores en una hora, sumando todos los orígenes
MINUTOS_ALTA_TOTP = 10
VENTANA_FALLOS_MIN = 15
USUARIO_ID = b"clarita-emisor-1"


class AuthError(Exception):
    def __init__(self, mensaje: str, codigo: int = 400):
        super().__init__(mensaje)
        self.codigo = codigo


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def _iso(d: datetime) -> str:
    return d.isoformat(timespec="seconds")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Acceso:
    def __init__(self, db, rp_id: str, origen: str, nombre: str = "Clarita", clave_alta: str = "", reloj=_ahora, secreto: str = ""):
        self.db, self.rp_id, self.origen, self.nombre = db, rp_id, origen, nombre
        self.clave_alta, self.reloj, self.secreto = clave_alta, reloj, secreto

    # ---------- límites ----------
    def _controlar(self, origen: str) -> None:
        desde = _iso(self.reloj() - timedelta(minutes=VENTANA_FALLOS_MIN))
        if self.db.fallos_recientes(desde, origen) >= MAX_FALLOS_ORIGEN or self.db.fallos_recientes(desde) >= MAX_FALLOS_TOTAL:
            raise AuthError("Demasiados intentos fallidos. Esperá unos minutos.", 429)

    def _fallo(self, origen: str, mensaje: str, codigo: int = 403) -> AuthError:
        self.db.registrar_intento(origen, False, _iso(self.reloj()))
        return AuthError(mensaje, codigo)

    # ---------- sesiones ----------
    def _crear_sesion(self, agente: str) -> str:
        token = secrets.token_urlsafe(32)
        ahora = self.reloj()
        self.db.crear_sesion(_hash(token), _iso(ahora), _iso(ahora + timedelta(hours=HORAS_SESION)), (agente or "")[:200])
        return token

    def sesion_valida(self, token: str | None) -> bool:
        if not token:
            return False
        s = self.db.sesion(_hash(token))
        if not s:
            return False
        ahora = self.reloj()
        if s["expira"] < _iso(ahora) or s["ultimo"] < _iso(ahora - timedelta(minutes=MINUTOS_INACTIVIDAD)):
            return False
        self.db.tocar_sesion(_hash(token), _iso(ahora))
        return True

    def salir(self, token: str | None) -> None:
        if token:
            self.db.revocar_sesiones(_hash(token))

    def estado(self, token: str | None) -> dict:
        return {"autenticado": self.sesion_valida(token), "hay_dispositivos": bool(self.db.credenciales()),
                "hay_totp": self._totp() is not None}

    # ---------- app autenticadora (Google Authenticator) ----------
    def _totp(self) -> dict | None:
        crudo = self.db.sistema_get("totp")
        if not crudo:
            return None
        try:
            d = json.loads(crudo)
            return d if isinstance(d, dict) and d.get("s") else None
        except ValueError:
            return None

    def _hay_algun_metodo(self) -> bool:
        return bool(self.db.credenciales()) or self._totp() is not None

    def totp_iniciar_alta(self, token: str | None, clave: str, origen: str) -> dict:
        """Genera el secreto y el QR. Con un método ya activo exige sesión; si no, la clave de alta."""
        self._controlar(origen)
        if self._hay_algun_metodo():
            if not self.sesion_valida(token):
                raise self._fallo(origen, "Para cambiar la app autenticadora tenés que haber iniciado sesión.")
        else:
            if not self.clave_alta:
                raise AuthError("Falta configurar CLARITA_ENROLL_KEY en el servidor.", 500)
            if not secrets.compare_digest(str(clave or ""), self.clave_alta):
                raise self._fallo(origen, "La clave de alta no es correcta.")
        secreto = totp.nuevo_secreto()
        desafio_id = secrets.token_urlsafe(16)
        ahora = self.reloj()
        self.db.guardar_desafio(desafio_id, totp.cifrar(secreto, self.secreto), "totp_alta",
                                _iso(ahora + timedelta(minutes=MINUTOS_ALTA_TOTP)), _iso(ahora))
        enlace = totp.uri(secreto, "titular", self.nombre)
        return {"desafio": desafio_id, "secreto": secreto, "uri": enlace, "qr": totp.qr_data_url(enlace)}

    def totp_confirmar_alta(self, token: str | None, desafio_id: str, codigo: str, origen: str, agente: str = "") -> str | None:
        """Activa la app SOLO si el usuario demuestra que ya la configuró (escribe un código válido)."""
        self._controlar(origen)
        cifrado = self.db.ver_desafio(str(desafio_id), "totp_alta", _iso(self.reloj()))
        if not cifrado:
            raise self._fallo(origen, "El alta venció. Empezá de nuevo.")
        primero = not self._hay_algun_metodo()
        if not primero and not self.sesion_valida(token):
            raise self._fallo(origen, "Hace falta una sesión iniciada.")
        secreto = totp.descifrar(cifrado, self.secreto)
        paso = totp.verificar(secreto, codigo, self.reloj().timestamp()) if secreto else None
        if paso is None:
            raise self._fallo(origen, "Ese código no coincide. Revisá la hora del teléfono y probá con el siguiente.")
        self.db.sistema_set("totp", json.dumps({"s": totp.cifrar(secreto, self.secreto), "paso": paso, "creado": _iso(self.reloj())}))
        self.db.borrar_desafio(str(desafio_id))
        self.db.registrar_intento(origen, True, _iso(self.reloj()))
        return self._crear_sesion(agente) if primero else None

    def totp_login(self, codigo: str, origen: str, agente: str = "") -> str:
        self._controlar(origen)
        desde = _iso(self.reloj() - timedelta(minutes=60))
        if self.db.fallos_recientes(desde) >= MAX_FALLOS_TOTP_HORA:
            raise AuthError("Demasiados intentos fallidos. Esperá un rato.", 429)
        d = self._totp()
        if not d:
            raise AuthError("Todavía no hay una app autenticadora registrada.", 409)
        secreto = totp.descifrar(d["s"], self.secreto)
        ultimo = int(d.get("paso", -1))
        paso = totp.verificar(secreto, codigo, self.reloj().timestamp(), ultimo) if secreto else None
        if paso is None:
            if secreto and totp.ya_usado(secreto, codigo, self.reloj().timestamp(), ultimo):
                raise AuthError("Ese código ya se usó. Esperá a que la app muestre uno nuevo (cambia cada 30 segundos).", 403)
            raise self._fallo(origen, "Código incorrecto.")
        d["paso"] = paso
        self.db.sistema_set("totp", json.dumps(d))
        self.db.registrar_intento(origen, True, _iso(self.reloj()))
        return self._crear_sesion(agente)

    # ---------- registro de un dispositivo ----------
    def opciones_registro(self, token: str | None, clave: str, origen: str) -> dict:
        self._controlar(origen)
        if self._hay_algun_metodo():   # con passkeys O con Google Authenticator ya activo: hace falta tener sesión
            if not self.sesion_valida(token):
                raise self._fallo(origen, "Para agregar otro dispositivo tenés que haber iniciado sesión.")
        else:
            if not self.clave_alta:
                raise AuthError("Falta configurar CLARITA_ENROLL_KEY en el servidor.", 500)
            if not secrets.compare_digest(str(clave or ""), self.clave_alta):
                raise self._fallo(origen, "La clave de alta no es correcta.")
        opciones = generate_registration_options(
            rp_id=self.rp_id,
            rp_name=self.nombre,
            user_id=USUARIO_ID,
            user_name="titular",
            user_display_name=self.nombre,
            attestation=AttestationConveyancePreference.NONE,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.PREFERRED, user_verification=UserVerificationRequirement.REQUIRED
            ),
            exclude_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(c["id"])) for c in self.db.credenciales()],
        )
        return self._guardar_desafio("registro", opciones)

    def verificar_registro(self, token: str | None, desafio_id: str, credencial: dict, nombre: str, origen: str, agente: str = "") -> str | None:
        self._controlar(origen)
        desafio = self.db.usar_desafio(str(desafio_id), "registro", _iso(self.reloj()))
        if not desafio:
            raise self._fallo(origen, "El pedido de registro venció. Probá de nuevo.")
        primero = not self.db.credenciales()
        if not primero and not self.sesion_valida(token):
            raise self._fallo(origen, "Hace falta una sesión iniciada.")
        try:
            v = verify_registration_response(
                credential=json.dumps(credencial), expected_challenge=base64url_to_bytes(desafio),
                expected_rp_id=self.rp_id, expected_origin=self.origen, require_user_verification=True,
            )
        except Exception as exc:
            raise self._fallo(origen, f"No pude verificar el dispositivo: {exc}") from exc
        self.db.agregar_credencial(
            bytes_to_base64url(v.credential_id), bytes_to_base64url(v.credential_public_key), v.sign_count,
            (nombre or "Dispositivo").strip()[:60], _iso(self.reloj()),
        )
        self.db.registrar_intento(origen, True, _iso(self.reloj()))
        return self._crear_sesion(agente) if primero else None

    # ---------- entrar ----------
    def opciones_login(self, origen: str) -> dict:
        self._controlar(origen)
        creds = self.db.credenciales()
        if not creds:
            raise AuthError("Todavía no hay ningún dispositivo registrado.", 409)
        opciones = generate_authentication_options(
            rp_id=self.rp_id,
            allow_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(c["id"])) for c in creds],
            user_verification=UserVerificationRequirement.REQUIRED,
        )
        return self._guardar_desafio("login", opciones)

    def verificar_login(self, desafio_id: str, credencial: dict, origen: str, agente: str = "") -> str:
        self._controlar(origen)
        desafio = self.db.usar_desafio(str(desafio_id), "login", _iso(self.reloj()))
        if not desafio:
            raise self._fallo(origen, "El pedido de ingreso venció. Probá de nuevo.")
        cred = self.db.credencial(str(credencial.get("id", "")))
        if not cred:
            raise self._fallo(origen, "Ese dispositivo no está autorizado.")
        try:
            v = verify_authentication_response(
                credential=json.dumps(credencial), expected_challenge=base64url_to_bytes(desafio),
                expected_rp_id=self.rp_id, expected_origin=self.origen,
                credential_public_key=base64url_to_bytes(cred["clave_publica"]),
                credential_current_sign_count=cred["contador"], require_user_verification=True,
            )
        except Exception as exc:
            raise self._fallo(origen, f"No pude verificar el ingreso: {exc}") from exc
        self.db.actualizar_contador(cred["id"], v.new_sign_count)
        self.db.registrar_intento(origen, True, _iso(self.reloj()))
        return self._crear_sesion(agente)

    def _guardar_desafio(self, tipo: str, opciones) -> dict:
        desafio_id = secrets.token_urlsafe(16)
        ahora = self.reloj()
        self.db.guardar_desafio(desafio_id, bytes_to_base64url(opciones.challenge), tipo,
                                _iso(ahora + timedelta(minutes=MINUTOS_DESAFIO)), _iso(ahora))
        return {"desafio": desafio_id, "opciones": json.loads(options_to_json(opciones))}

    # ---------- dispositivos y sesiones ----------
    def dispositivos(self) -> dict:
        ahora = _iso(self.reloj())
        return {
            "dispositivos": [{"id": c["id"], "nombre": c["nombre"], "creado": c["creado"]} for c in self.db.credenciales()],
            "sesiones": len(self.db.sesiones(ahora)),
            "totp": self._totp() is not None,
        }

    def cortar_todo(self) -> tuple[int, int]:
        """Pánico: nadie entra hasta volver a registrar un dispositivo con la clave de alta."""
        sesiones, creds = self.db.revocar_sesiones(), self.db.revocar_credenciales()
        creds += self.db.borrar_sistema("totp")
        return sesiones, creds
