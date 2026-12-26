# Clarita

Tu facturadora personal de **Factura C electrónica** (monotributo) usando los web services oficiales de ARCA (ex AFIP):

- **WSAA** para autenticarse con tu certificado digital.
- **WSFEv1** para pedir el CAE de cada factura.

Le decís el cliente y el monto, y Clarita pide el CAE, arma el PDF con el QR obligatorio, lo guarda en la base de datos y (si querés) te lo manda por mail.

```bash
python -m clarita facturar "Juan Pérez" 150000
```

> Arranca en **homologación** (el ambiente de pruebas de ARCA, sin validez fiscal). Cuando todo funcione, cambiás una línea y pasás a producción.

---

## Uso diario: la página (sin comandos)

Hacé doble clic en **`iniciar.bat`** (o `python -m clarita web`). Se abre Clarita en tu navegador:

- escribís «facturale 50.000 a pedro» y te muestra qué entendió;
- confirmás (en homologación con un botón; en producción con el código que te llega por mail);
- ves tus facturas con el PDF, el resumen por fechas o por cliente, y cargás clientes.

Corre solo en tu computadora (`127.0.0.1`), no se ve desde la red. Para probar sin mail, en `[seguridad]` poné `confirmacion = pantalla`; en producción ese modo está bloqueado.

## Límites del Monotributo

La pestaña **Límites** muestra cuánto facturaste en el período que ARCA usa para la próxima recategorización (enero a diciembre, o julio a junio) contra el tope anual de tu categoría (la elegís en «Mi ficha»), con barra de avance y una grilla mes a mes en verde, amarillo y rojo con su porcentaje. Avisa cuando te acercás (70 % amarillo, 90 % rojo), cuando superás tu categoría y cuando estás cerca del tope máximo de servicios. Además, al pedir una factura te dice cómo te deja respecto del tope.

**Importante:** los topes que trae cargados salen de sitios secundarios, no de ARCA. Confirmalos en arca.gob.ar y corregilos desde la misma pestaña (ARCA los actualiza dos veces por año). Cuenta las facturas de producción de Clarita más los ajustes que cargues a mano en la misma pestaña (lo facturado antes de usar Clarita y las notas de crédito, en negativo). Solo cubre el tope anual de facturación; no controla los otros límites del régimen.

## Agenda de facturación

En la pestaña **Agenda** cargás las facturas que se repiten (cliente, importe, detalle, servicio, cada cuánto y el primer vencimiento). Cuando llega la fecha, arriba de la pantalla principal aparece «Te toca facturar» con tres botones: **Preparar factura**, **Mañana** y **Omitir**. Clarita **nunca emite sola**: «Preparar» arma el pedido y pasa por lo de siempre (topes, aviso del Monotributo y, en producción, el código por mail). Al emitir, el vencimiento pasa al período siguiente; si cancelás, queda como estaba.

`python -m clarita agenda` lista los vencimientos y `python -m clarita agenda --avisar` manda un mail con los que vencen hoy (sirve para una tarea programada de Windows).

## Versión publicada (Vercel + Neon + Google KMS)

La misma app, para usarla desde el teléfono. Cambia el acceso y dónde vive todo:

- **Acceso:** passkeys (Face ID, huella o PIN del teléfono), sin contraseñas. El primer dispositivo se registra con una *clave de alta* (`CLARITA_ENROLL_KEY`); después, agregar otro exige tener sesión. Las sesiones duran 12 h (2 h sin usar), se guardan hasheadas y se cortan todas con el botón de pánico. Intentos fallidos limitados.
- **Datos:** Postgres (Neon). Los tickets de ARCA y los PDF se guardan en la base (la nube no tiene disco).
- **Clave de ARCA:** en Google Cloud KMS, sin ninguna clave guardada en Vercel (federación OIDC). En homologación se puede usar `ARCA_CERT_PEM` y `ARCA_KEY_PEM` como variables *Sensitive*; en producción **no se permite**.
- **Confirmación:** siempre código por mail (Resend). El modo «pantalla» solo existe en homologación.
- **Agenda:** un cron diario (`/api/cron/agenda`, protegido con `CRON_SECRET`) te manda por mail lo que toca facturar. No emite nada.

Variables de entorno (todas en Vercel; las marcadas con 🔒 como *Sensitive*):

| Variable | Qué es |
|---|---|
| `DATABASE_URL` 🔒 | cadena de conexión de Neon (con `?sslmode=require`) |
| `CLARITA_ORIGIN` | dirección pública, `https://…` (también se usa para aceptar solo ese host) |
| `CLARITA_SECRETO` 🔒 | texto al azar de 32+ caracteres (firma los códigos del mail) |
| `CLARITA_ENROLL_KEY` 🔒 | clave de alta del primer dispositivo (16+ caracteres) |
| `CRON_SECRET` 🔒 | texto al azar; Vercel lo manda al cron |
| `RESEND_API_KEY` 🔒 | clave de Resend con permiso solo de envío |
| `ANTHROPIC_API_KEY` 🔒 | clave de Anthropic para que Clarita entienda frases libres con IA (opcional; sin ella usa reglas simples) |
| `CLARITA_MODELO` | modelo de IA; por defecto `claude-fable-5-2` (el más capaz) |
| `CLARITA_IA` | `false` apaga la IA sin sacar la clave |
| `CLARITA_CUIT`, `CLARITA_RAZON_SOCIAL`, `CLARITA_DOMICILIO` | tus datos (la ficha se edita después desde la página) |
| `CLARITA_EMAIL_A` | tu mail, donde llegan los códigos |
| `CLARITA_AMBIENTE` | `homologacion` (por defecto) o `produccion` |
| `CLARITA_KMS_VERSION`, `CLARITA_ARCA_CERT_PEM`, `CLARITA_GCP_AUDIENCIA`, `CLARITA_GCP_CUENTA` | firma con KMS (obligatorio en producción) |
| `ARCA_CERT_PEM`, `ARCA_KEY_PEM` 🔒 | solo homologación sin KMS |

Si falta algo, la página responde 503 y dice qué variable falta. El tope por factura y por día se ajustan con `CLARITA_TOPE_FACTURA`, `CLARITA_MAX_FACTURAS_DIA` y `CLARITA_MAX_IMPORTE_DIA`.

### Entrar con Google Authenticator (o con Face ID)

La primera vez, la pantalla de ingreso pide la clave de alta (`CLARITA_ENROLL_KEY`) y ofrece dos caminos: **Google Authenticator**
(código de 6 dígitos, anda en cualquier aparato) o **passkey** (Face ID / huella). Con Google Authenticator se muestra un QR, una clave
para copiar y un enlace «Abrir en Google Authenticator» (para cuando el QR hay que escanearlo desde el mismo teléfono). La app solo
se activa cuando escribís un código válido.

- El secreto se guarda **cifrado** con una clave derivada de `CLARITA_SECRETO`: la base sola no alcanza para generar códigos.
- Un código sirve una sola vez; se toleran ±30 s de diferencia de reloj.
- Más estricto que las passkeys: 5 errores por origen cada 15 minutos y 10 en total por hora, porque son solo 6 dígitos.
- El botón de pánico borra también el secreto: para volver hay que usar la clave de alta.

## Avisos y ajuste por IPC

Además de la agenda, los topes, la recategorización, la cuota y el resumen semanal, Clarita avisa: precios a actualizar por IPC,
clientes habituales sin facturar en el mes, proyección del tope, vencimiento del certificado de ARCA, importes sin cambios hace
6 meses, el cierre del mes anterior (con CSV en Resumen) y fallas de sincronización o de envío.

**Ajuste por IPC:** en cada vencimiento de la Agenda elegís cada cuántos meses se ajusta y desde cuándo rige el precio. Cuando toca,
propone el valor nuevo con el IPC nacional del INDEC (datos.gob.ar) acumulado de los últimos N meses publicados, y dice cuáles usó.
El precio solo cambia si tocás «Aplicar nuevo precio». Revisá que coincida con el índice y la fórmula de cada contrato.

## Conector con Claude (Duet), de solo lectura

Apagado por defecto. Para usarlo (solo en la versión publicada):

1. En Vercel, agregá la variable `CLARITA_CONECTOR=true` y volvé a desplegar.
2. En Clarita, **Mi ficha → Conectar con Claude → Permitir conexión** (dura 10 minutos).
3. En Claude, agregá un conector personalizado con la dirección `https://tu-clarita/mcp` y autorizalo.

Claude puede leer facturas, nombres de clientes, importes, agenda, topes y avisos. No puede emitir, editar ni ver códigos.
Se corta con **Desconectar todo** o con el botón de pánico.

## Botón de pánico

El botón rojo de la página (o `python -m clarita panico`) hace, en este orden y sin que un paso fallido frene a los demás:

1. **Bloquea la app**: no se pide ni se emite nada.
2. **Apaga la clave en Google KMS** (cuando esté configurada): el certificado queda inservible.
3. **Borra los tickets de acceso a ARCA** guardados.
4. **Te avisa por mail** y deja constancia en el registro de auditoría.

Lo que **no** puede hacer es borrar tu relación con el servicio en ARCA (requiere tu clave fiscal, que la app nunca tiene): la pantalla te muestra los pasos. **Desbloquear no se puede desde la página**, a propósito: `python -m clarita desbloquear` en tu computadora y, si había KMS, reactivar la clave a mano en la consola de Google.

## 1. Instalación (una sola vez)

Necesitás Python 3.10 o más nuevo.

```bash
git clone https://github.com/macostantino/clarita.git
cd clarita
python -m venv .venv
source .venv/bin/activate        # en Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp config.example.ini config.ini # en Windows: copy config.example.ini config.ini
```

Abrí `config.ini` y completá tus datos (CUIT, nombre, domicilio, inicio de actividades, Ingresos Brutos).
`config.ini`, la carpeta `certs/`, la base de datos y los PDF **no se suben a GitHub** (están en `.gitignore`).

## 2. Certificado de homologación (pruebas)

1. Generá la clave privada y el pedido de certificado:
   ```bash
   python -m clarita certificado
   ```
   Te crea `certs/clarita.key` (privada, no la compartas) y `certs/clarita.csr`.
2. Entrá a [arca.gob.ar](https://www.arca.gob.ar) con tu **clave fiscal**.
3. Si no lo tenés, en **Administrador de Relaciones de Clave Fiscal → Adherir servicio** buscá **"WSASS - Autogestión Certificados Homologación"** y adherilo.
4. Abrí **WSASS**:
   - **Nuevo Certificado**: nombre `clarita`, pegá el contenido completo de `certs/clarita.csr` y apretá **Crear DN y obtener certificado**.
   - Copiá el certificado que aparece (desde `-----BEGIN CERTIFICATE-----` hasta `-----END CERTIFICATE-----`) en un archivo `certs/clarita.crt`.
   - **Crear autorización a servicio**: elegí el certificado `clarita`, tu CUIT y el servicio **wsfe**.
5. Probá la conexión:
   ```bash
   python -m clarita estado
   ```
   Tiene que mostrar los servidores en `OK` y el último número de factura.

## 3. Cargar clientes

En la página, pestaña **Clientes → Cargar cliente desde el PDF de una factura propia**: elegís una o varias facturas tuyas (el PDF original de ARCA, por ejemplo de «Comprobantes en línea») y Clarita completa nombre, documento, condición frente al IVA y domicilio. No guarda nada hasta que lo revisás.

Desde la terminal:

```bash
# Persona física identificada con DNI
python -m clarita cliente agregar "Juan Pérez" --dni 30123456 --iva consumidor_final --email juan@mail.com

# Empresa responsable inscripta
python -m clarita cliente agregar "Acme SA" --cuit 30-71234567-1 --iva ri --domicilio "Av. Corrientes 1234, CABA"

# Otro monotributista
python -m clarita cliente agregar "Ana López" --cuit 27-11222333-4 --iva monotributo

# Consumidor final sin identificar
python -m clarita cliente agregar "Consumidor Final" --sin-doc --iva consumidor_final

python -m clarita cliente listar
python -m clarita cliente editar 2 --email nuevo@acme.com
```

Condiciones frente al IVA (`--iva`), obligatorias para ARCA desde la RG 5616:
`ri`, `exento`, `consumidor_final`, `monotributo`, `no_categorizado`, `proveedor_exterior`, `cliente_exterior`, `iva_liberado`, `monotributo_social`, `iva_no_alcanzado`, `monotributo_promovido`.

## 3 bis. Base de datos en Postgres (Neon)

Por defecto Clarita guarda todo en un SQLite local (`data/clarita.db`). Para usar Postgres, por ejemplo [Neon](https://neon.tech) (plan gratis):

1. Creá un proyecto en Neon y copiá la **connection string** (`postgresql://...?sslmode=require`).
2. Pegala en `config.ini`, sección `[rutas]`, como `database_url = ...` (o exportá la variable `DATABASE_URL`, que tiene prioridad). `config.ini` no se sube a GitHub: **nunca pegues esa cadena en el repo ni en un chat**.
3. Las tablas se crean solas la primera vez. Si ya tenías datos en SQLite:
   ```bash
   python -m clarita migrar-db   # copia clientes y facturas; se puede repetir sin duplicar
   ```

Si ponés `database_url`, el SQLite deja de usarse. Los tests con Postgres corren con `TEST_DATABASE_URL=<base descartable> python -m pytest`.

## 4. Facturar

```bash
python -m clarita facturar "Juan Pérez" 150000
python -m clarita facturar acme "250.000,50" --detalle "Consultoría noviembre" --desde 01/11/2026 --hasta 30/11/2026
python -m clarita facturar "#3" 80000 -y          # por id, sin pedir confirmación
python -m clarita facturas                          # últimas facturas emitidas
```

- El cliente se busca por nombre (o parte, sin importar acentos), documento o `#id`.
- Todas las facturas son de contado y llevan la fecha de hoy. Sin período facturado ni vencimiento: ARCA exige esas fechas en servicios, así que Clarita manda la de hoy en las tres y el PDF no las muestra. El mes o lo que haga falta lo escribís en la descripción. Si de todos modos hace falta un período, en la página se completan «Período desde / Hasta»: va a ARCA y sale en el PDF, con vencimiento en la fecha de emisión.
- El PDF queda en `facturas/`.

## 4 bis. Resúmenes y pedidos con confirmación por código

```bash
python -m clarita resumen                                   # del 1° del mes a hoy
python -m clarita resumen --desde 01/11/2026 --hasta 30/11/2026
python -m clarita resumen --cliente acme --desde 01/01/2026   # un cliente en particular

python -m clarita pedir acme 250000 --detalle "Consultoría"  # te llega un código por mail
python -m clarita confirmar 7                                # pide el código y recién ahí emite
python -m clarita pedidos                                    # estado de los pedidos
```

El código es de 6 dígitos, vale solo para ese pedido (cliente e importe), vence a los 10 minutos, sirve una vez y se anula tras 3 errores. Los topes (monto por factura, facturas e importe por día) están en `[seguridad]` de `config.ini`. Hace falta `[email] habilitado = true` y la variable de entorno `CLARITA_SECRETO` (texto largo al azar, para firmar los códigos).

### Escribirle lo que querés

```bash
python -m clarita decir "facturale 50.000 a pedro"
python -m clarita decir "facturale 80 mil a Acme por Consultoría de noviembre"
python -m clarita decir "cuánto facturé en noviembre"
python -m clarita decir "cuánto le facturé a pedro este año"
```

Las frases se entienden con reglas, sin mandarlas a ningún servicio externo. Si algo es ambiguo (dos clientes que coinciden, falta el monto) te lo dice y no adivina. **«Facturale…» nunca emite**: solo crea el pedido y te manda el código por mail; la factura sale cuando lo confirmás.

## 5. Mandar el PDF y los códigos por mail (opcional)

Se usa [Resend](https://resend.com) (plan gratis). No hace falta ninguna contraseña de mail.

1. Creá una cuenta en Resend con tu mail, entrá a **API Keys** y creá una clave con permiso **"Sending access"**.
2. Guardala como variable de entorno. En Windows (consola), reemplazando el texto:
   ```
   setx RESEND_API_KEY "re_xxxxxxxx"
   ```
   Cerrá y abrí la consola. **Nunca la pegues en `config.ini`, en el repo ni en un chat.** Si se filtra, la borrás en Resend y creás otra.
3. En `config.ini`, sección `[email]`: `habilitado = true` y `enviar_a = tu mail` (el de tu cuenta de Resend).

Con el remitente de prueba (`onboarding@resend.dev`) solo se puede mandar a la dirección de tu cuenta de Resend, que alcanza para vos. Para mandar a tus clientes o a otros usuarios hay que verificar un dominio propio en Resend y cambiar `remitente`.

## 6. Pasar a producción (facturas reales)

1. **Punto de venta**: en ARCA, **Administración de puntos de venta y domicilios → A/B/M de Puntos de venta → Agregar**. Elegí el sistema **"Factura Electrónica - Monotributo - Web Services"**. Anotá el número (no puede ser el mismo que usás en "Comprobantes en línea").
2. **Certificado de producción**: en `config.ini` cambiá
   ```ini
   certificado = certs/produccion.crt
   clave = certs/produccion.key
   ```
   y corré `python -m clarita certificado --alias clarita-prod`.
3. En ARCA, adherí **"Administración de Certificados Digitales"** (Administrador de Relaciones → Adherir servicio). Entrá, **Agregar alias** `clarita-prod`, subí `certs/clarita-prod.csr` y descargá el certificado como `certs/produccion.crt`.
4. En **Administrador de Relaciones de Clave Fiscal → Nueva Relación → Buscar → ARCA → WebServices → Facturación Electrónica**. En "Representante" elegí el computador fiscal `clarita-prod` y confirmá.
5. En `config.ini`: `ambiente = produccion` y `punto_venta = <el número del paso 1>`.
6. `python -m clarita estado` y tu primera factura real.

## Pruebas

```bash
pip install pytest
python -m pytest
```

Las pruebas simulan las respuestas de ARCA; no necesitan certificado ni conexión.

## Cómo está armado

| Archivo | Qué hace |
|---|---|
| `clarita/wsaa.py` | Firma el ticket de acceso (CMS) y lo guarda en `data/` mientras dure (12 h). |
| `clarita/wsfe.py` | Último número autorizado, pedido de CAE, consulta de comprobantes. |
| `clarita/pdf.py` | PDF con el formato de ARCA y el QR (RG 4892). |
| `clarita/db.py` | Clientes y facturas emitidas en Postgres (Neon) o SQLite. |
| `clarita/facturador.py` | Une todo. Si se corta la conexión al pedir el CAE, consulta a ARCA si la factura igual quedó autorizada. |
| `clarita/cli.py` | Comandos. |
