# Correcciones — tareas y corrección automática con IA

Aplicación web para un profesor particular:

1. El profesor crea alumnos y les asigna tareas con un PDF de enunciado.
2. El alumno sube su solución en PDF.
3. En segundo plano, **Gemini** lee el enunciado y la entrega y escribe una corrección en **LaTeX**.
4. El servidor la compila a PDF. Si no compila, Gemini arregla el LaTeX y se reintenta.
5. El profesor revisa la corrección y, si le convence, la **envía**: el alumno recibe un correo de aviso y la descarga desde su panel.

Nada llega al alumno hasta que el profesor pulsa «Enviar».

```
Alumno ──sube PDF──▶ FastAPI ──▶ cola (tabla en MariaDB) ──▶ worker (hilo en segundo plano)
                       │                                     │  1. Gemini: enunciado.pdf + entrega.pdf → LaTeX
                       │                                     │  2. filtro de seguridad + latexmk/pdflatex
                       │                                     │  3. ¿error? log → Gemini → reintento (máx. 3)
                       ▼                                     ▼
              MariaDB (tablas corr_files)  ◀── .tex + PDF ────┘   estado: «lista para revisar»
Profesor ──revisa──▶ Enviar ──▶ Resend (correo) ──▶ el alumno descarga la corrección
```

**Tecnologías**
- Python 3.12 + FastAPI, con plantillas Jinja2 y HTML/CSS/JS sin frameworks.
- SQLAlchemy sobre **MariaDB/MySQL**. Los PDF se guardan **en la misma MariaDB** (troceados en filas de 1 MB); Supabase Storage es opcional.
- Todas las tablas llevan el prefijo `corr_`, así que pueden convivir con otras tablas en la misma base de datos (por ejemplo, la de un servidor de juego).
- Gemini (SDK `google-genai`).
- Resend para el correo.
- TeX Live dentro de la imagen Docker.
- Render para el despliegue.

---

## Índice
1. [Qué necesitas](#1-qué-necesitas)
2. [Base de datos MariaDB/MySQL](#2-base-de-datos-mariadbmysql)
3. [Supabase Storage (buckets)](#3-supabase-storage-buckets)
4. [Clave de Gemini](#4-clave-de-gemini)
5. [Correo con Resend](#5-correo-con-resend)
6. [Subir el código a GitHub](#6-subir-el-código-a-github)
7. [Desplegar en Render](#7-desplegar-en-render)
8. [Probar el flujo completo](#8-probar-el-flujo-completo)
9. [Desarrollo local y tests](#9-desarrollo-local-y-tests)
10. [Variables de entorno](#10-variables-de-entorno)
11. [Seguridad](#11-seguridad)
12. [Protección de datos (RGPD)](#12-protección-de-datos-rgpd)
13. [Personalizar](#13-personalizar)
14. [Solución de problemas](#14-solución-de-problemas)

---

## 1. Qué necesitas

| Servicio | Para qué | Coste orientativo |
|---|---|---|
| **Render** | Ejecutar la app (Docker). Render construye la imagen por ti: **no necesitas tener Docker instalado**. | Gratis (plan *free*) o ~7 $/mes (*starter*) |
| **MariaDB/MySQL** | Usuarios, tareas, entregas y la cola de trabajos | El de tu hosting o un proveedor gestionado |
| **Supabase** (opcional) | Guardar los PDF fuera de la BD, si lo prefieres | Gratis hasta 1 GB |
| **Google AI Studio** | Clave de la API de Gemini | Pago por uso (céntimos por corrección) |
| **Resend** | Correo de aviso al alumno | Gratis hasta 3000 correos/mes |
| **GitHub** | Repositorio desde el que despliega Render | Gratis |

> Render **no ofrece MariaDB/MySQL gestionado**. La base de datos tiene que estar en otro sitio (tu hosting, un VPS o un proveedor de MySQL gestionado) y ser accesible desde internet.

---

## 2. Base de datos MariaDB/MySQL

**Las tablas se crean solas** la primera vez que arranca la app (InnoDB, `utf8mb4`). Solo tienes que crear la base de datos y un usuario.

1. Entra en tu MariaDB con un usuario administrador (consola `mysql`, phpMyAdmin o el panel de tu hosting) y ejecuta:

   ```sql
   CREATE DATABASE correcciones CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
   CREATE USER 'correcciones'@'%' IDENTIFIED BY 'pon-aqui-una-contraseña-larga';
   GRANT ALL PRIVILEGES ON correcciones.* TO 'correcciones'@'%';
   FLUSH PRIVILEGES;
   ```

2. **Permite conexiones remotas**. El servidor debe escuchar en una IP pública (`bind-address`) y el cortafuegos debe abrir el puerto 3306.
   - Si tu proveedor usa una lista blanca de IP, añade las **IP de salida de Render**: servicio → pestaña **Connect** → **Outbound**.
   - Algunos hostings compartidos solo permiten conexiones desde el propio hosting. En ese caso necesitas un MySQL gestionado.

3. Compón la URL de conexión:

   ```
   mysql+pymysql://correcciones:CONTRASEÑA@host.de.tu.bd:3306/correcciones?charset=utf8mb4
   ```

   - Si la contraseña tiene caracteres especiales (`@ : / ? # &`), codifícala:
     `python -c "from urllib.parse import quote; print(quote('mi@clave', safe=''))"`
   - Si tu proveedor exige TLS, añade al final: `&ssl_ca=/etc/ssl/certs/ca-certificates.crt`

Si prefieres crear las tablas a mano, tienes el SQL en [docs/schema_mariadb.sql](docs/schema_mariadb.sql). No es necesario.

---

## 3. Almacenamiento de los PDF

**Por defecto no hay que hacer nada:** los PDF se guardan en MariaDB (tablas `corr_files` y `corr_file_chunks`) y siempre se descargan a través de la app, que comprueba permisos.
Cada entrega ocupa lo que pese el PDF (normalmente 1–5 MB); vigila el espacio de tu base de datos.

Si prefieres guardarlos en **Supabase Storage** (opcional):

1. En [supabase.com](https://supabase.com), crea un proyecto: **New project**. Elige una región de la UE, por ejemplo *Central EU (Frankfurt)*.
2. Copia los datos de conexión:
   - **Project URL** (`https://xxxx.supabase.co`): *Project Settings → Data API* o el botón **Connect**. Va en `SUPABASE_URL`.
   - **Clave secreta**: *Project Settings → API Keys*. Vale la *secret key* (`sb_secret_...`) o la clave heredada `service_role`. Va en `SUPABASE_KEY`.
   - ⚠️ No uses la clave `anon`/*publishable*, que no puede gestionar buckets privados. La clave secreta solo vive en Render: no la pongas nunca en el código ni en el navegador.
3. **Buckets**: no hace falta crearlos. Al arrancar, la app crea tres buckets **privados**: `enunciados`, `entregas` y `correcciones`.
   - Si prefieres crearlos a mano: *Storage → New bucket*, con ese nombre y **Public bucket desactivado**.
4. No hace falta configurar políticas (RLS) de Storage. Los buckets son privados y solo el servidor accede, con la clave secreta. Los PDF se descargan con **URLs firmadas de 60 segundos**, que se generan solo después de comprobar que el usuario tiene permiso.

---

## 4. Clave de Gemini

1. En [aistudio.google.com](https://aistudio.google.com), ve a **Get API key → Create API key**. Va en `GEMINI_API_KEY`.
2. **Importante por privacidad.** En el nivel gratuito, Google puede usar el contenido enviado para mejorar sus productos. Como hay datos de alumnos (posiblemente menores), **activa la facturación del proyecto (nivel de pago)**. En el nivel de pago los datos no se usan para entrenar. Cada corrección cuesta céntimos.
3. **Modelo** (`GEMINI_MODEL`):
   - Por defecto `gemini-3.8-flash`: estable, rápido y barato.
   - Para asignaturas exigentes puedes probar un modelo *Pro*, como `gemini-3.1-pro-preview`.
   - Cualquier modelo que acepte PDF sirve. Lista actual: <https://ai.google.dev/gemini-api/docs/models>.

---

## 5. Correo

### Opción recomendada: tu Gmail con Google Apps Script (2 minutos)
1. Abre <https://script.google.com> con tu Gmail y pulsa **Nuevo proyecto**.
2. Borra lo que haya y pega el contenido de [docs/apps_script_correo.gs](docs/apps_script_correo.gs). Cambia `__SECRETO__` por un texto largo inventado, que será tu `GOOGLE_SCRIPT_SECRET`. Guarda.
3. Arriba, elige la función `probar` y pulsa **▶ Ejecutar**:
   - **Revisar permisos** → tu cuenta → *Configuración avanzada* → *Ir a… (no seguro)* → **Permitir**;
   - te llegará un correo de prueba.
4. Pulsa **Implementar → Nueva implementación**:
   - en el engranaje, elige **Aplicación web**;
   - *Ejecutar como*: **Yo**; *Quién tiene acceso*: **Cualquier usuario**;
   - pulsa **Implementar** y copia la **URL de la aplicación web**.
5. En Render (*Environment*), añade `GOOGLE_SCRIPT_URL` (esa URL) y `GOOGLE_SCRIPT_SECRET`.

Límite de Google: unos 100 destinatarios al día con una cuenta Gmail normal.

### Avisos de entregas al profesor

La app puede avisarte cuando un alumno entregue una solución o suba una nueva versión. Configura `TEACHER_NOTIFICATION_EMAIL` con tu dirección en las variables de entorno de Render (o en `.env` para un entorno local). El aviso utiliza el mismo proveedor de correo que los avisos de corrección.

### Alternativa: API de Gmail con OAuth
Render **bloquea el SMTP en el plan gratuito**, así que se usa la API de Gmail, que va por HTTPS. Los avisos salen desde tu Gmail (límite: unos 500 al día).

1. En <https://console.cloud.google.com/>, elige o crea un proyecto.
2. Activa la API de Gmail en <https://console.cloud.google.com/apis/library/gmail.googleapis.com> → **Habilitar**.
3. En <https://console.cloud.google.com/auth/overview> → **Comenzar**, configura la pantalla de consentimiento:
   - nombre `Correcciones` y tu Gmail como correo de asistencia;
   - en **Público**, elige *Externo*;
   - tu Gmail como contacto. Después pulsa **Crear**.
4. En **Público**, pulsa **Publicar aplicación** para pasarla a *En producción*. Si se queda en «Prueba», el permiso caduca cada 7 días.
5. En **Clientes → Crear cliente**, elige tipo **Aplicación de escritorio** y pulsa **Crear**. Copia el **ID de cliente** y el **secreto**.
6. Pégalos en `configuracion-nube.env` (`GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`) y haz **doble clic en `autorizar_gmail.bat`**:
   - en el navegador, elige tu cuenta;
   - aparecerá «Google no ha verificado esta app»: pulsa *Configuración avanzada → Ir a Correcciones* y después *Continuar*;
   - se guarda `GMAIL_REFRESH_TOKEN` y te llega un correo de prueba.
7. En Render (*Environment*), añade `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_REFRESH_TOKEN` y `GMAIL_SENDER`.

El permiso es **solo para enviar**: la app no puede leer tu correo. Puedes retirarlo cuando quieras en <https://myaccount.google.com/permissions>.

### Alternativa: Resend (requiere dominio propio)

1. Crea una cuenta en [resend.com](https://resend.com).
2. En **Domains → Add domain**, añade tu dominio (por ejemplo `tudominio.com`). Crea en tu proveedor DNS los registros que te indica (SPF/DKIM) y pulsa **Verify**.
3. En **API Keys → Create API key**, elige el permiso *Sending access*. Va en `RESEND_API_KEY`.
4. Rellena `MAIL_FROM` con una dirección de tu dominio verificado: `Clases particulares <avisos@tudominio.com>`.

> **Sin dominio propio:** puedes usar `onboarding@resend.dev`, pero Resend **solo deja enviar a tu propio correo** (el de tu cuenta). Sirve para probar, no para los alumnos.
> **Sin `RESEND_API_KEY`:** la app funciona igual y los correos se «simulan». La corrección se marca como enviada y el alumno la ve en su panel, pero no recibe el aviso.

---

## 6. Subir el código a GitHub

1. Crea en GitHub un repositorio **privado** y vacío llamado `correcciones`.
2. Desde la carpeta del proyecto:

   ```bash
   git init
   git add .
   git commit -m "Primera versión"
   git branch -M main
   git remote add origin https://github.com/TU_USUARIO/correcciones.git
   git push -u origin main
   ```

El archivo `.env`, con tus claves, está en `.gitignore`: **nunca se sube**.

---

## 7. Desplegar en Render

### Opción A: Blueprint (recomendada, usa `render.yaml`)
1. En [render.com](https://render.com), entra con tu cuenta de GitHub.
2. Ve a **New + → Blueprint** y elige el repositorio `correcciones`.
3. Render lee `render.yaml` y te pide las variables secretas. Rellena estas:
   - `DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_KEY`, `GEMINI_API_KEY`, `RESEND_API_KEY`, `MAIL_FROM`.
   - `ADMIN_USER` y `ADMIN_PASSWORD`: tu usuario de profesor. Usa una contraseña larga.
   - `PRIVACY_CONTROLLER` (por ejemplo «Nombre Apellidos, profesor particular») y `PRIVACY_CONTACT` (tu correo), para el aviso de privacidad.
   - `BASE_URL`: déjala vacía, salvo que uses un dominio propio.
   - `SECRET_KEY` la genera Render automáticamente.
4. Pulsa **Apply**. El primer *build* tarda 5–10 minutos porque instala TeX Live.
   - En el log del build debe aparecer: `OK: LaTeX compila (...); filtro y openin_any=p activos.`
   - Si falta algún paquete LaTeX, el build se detiene en ese paso con el error, en lugar de fallar más tarde.
5. Cuando termine, abre la URL `https://correcciones-xxxx.onrender.com`.

### Opción B: servicio manual
1. Ve a **New + → Web Service**, elige el repositorio y en **Language** selecciona **Docker**.
2. Elige región **Frankfurt** e instancia *Free* o *Starter*.
3. En **Environment**, añade las variables del paso A.3 y además `SECRET_KEY`. Genérala con `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
4. En **Advanced → Health Check Path**, pon `/healthz`.

### Notas sobre Render
- **Plan *free*:**
  - El servicio se duerme tras 15 minutos sin visitas y tarda unos 50 segundos en despertar.
  - Las correcciones empiezan en cuanto el alumno sube el PDF, así que no se ven afectadas.
  - Si el servidor se reinicia a mitad de una corrección, esta se reanuda sola una vez.
  - Si notas lentitud al compilar gráficas, pasa a *Starter*.
- Por seguridad, en Render la app **no arranca** si falta `DATABASE_URL` o Supabase. El disco de Render es efímero y se perderían datos.
- **Dominio propio:** *Settings → Custom Domains*. Después pon `BASE_URL=https://tu-dominio`, que es el enlace que aparece en los correos.

---

## 8. Probar el flujo completo

1. Abre la URL de Render y entra con `ADMIN_USER` / `ADMIN_PASSWORD`.
2. Ve a **Diagnóstico** y comprueba que todo está en *OK*. Después pulsa:
   - **Compilar ejemplo**: compila un documento con TikZ, pgfplots y tcolorbox en el servidor;
   - **Probar Gemini**: hace una llamada mínima al modelo;
   - **Enviar prueba**: manda un correo de prueba a tu dirección.
3. En **Alumnos → Nuevo alumno**, crea un alumno de prueba con usuario, contraseña inicial y un correo tuyo.
4. En **Tareas → Nueva tarea**, pon título, PDF del enunciado y fecha límite (opcional), y marca el alumno.
5. En una **ventana de incógnito**, entra como el alumno: **Mis tareas → Entregar** y sube un PDF con una solución.
   - Prueba también a subir un archivo que no sea PDF: debe rechazarse.
6. Vuelve a la ventana del profesor. En **Inicio** o **Entregas**, el estado pasa por *Entregada (en cola)*, *Corrigiendo* y *Lista para revisar*. Suele tardar 1–3 minutos y la pantalla de revisión se actualiza sola.
7. En la **pantalla de revisión** verás a la izquierda la entrega y el enunciado, y a la derecha la corrección generada. Prueba las acciones:
   - **Regenerar con indicaciones**, por ejemplo «añade una gráfica»;
   - **Descargar .tex**, editarlo y **Subir .tex editado**, que se compila en el servidor;
   - **Subir un PDF propio**, que sustituye la corrección.
8. Pulsa **Enviar corrección al alumno**. Al alumno le llega el correo y en su panel la tarea aparece como *Corregida*, con el botón para descargar la corrección.

---

## 9. Desarrollo local y tests

**Demostración rápida en Windows:** doble clic en `ejecutar_local.bat`. Arranca la app en http://localhost:8000 con la IA simulada y datos de ejemplo (profesor `profe`/`profe1234`, alumno `alumno`/`alumno1234`). No necesita claves.

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows   (en Linux/macOS: source .venv/bin/activate)
pip install -r requirements-dev.txt
copy .env.example .env          # Windows   (en Linux/macOS: cp .env.example .env)
```

Ajustes del `.env` para desarrollo:
- Rellena `ADMIN_USER` y `ADMIN_PASSWORD`.
- Deja **vacíos** `DATABASE_URL`, `SUPABASE_URL` y `SUPABASE_KEY`. Se usarán SQLite y una carpeta local, ambos en `./data`.
- `GEMINI_API_KEY` es opcional. Sin ella, las correcciones acaban en estado «error» con un mensaje claro.

```bash
uvicorn app.main:app --reload      # http://localhost:8000
pytest                             # tests (Gemini, LaTeX y correo simulados)
```

**Los tests** (`tests/`) cubren:
- login, CSRF, límite de intentos, permisos y CRUD;
- validación de PDF (tipo MIME, cabecera real, tamaño, archivos dañados);
- el pipeline completo con **Gemini simulado**: reintentos con el log de error, rendición tras 3 reintentos, documentos peligrosos bloqueados, entregas que cambian a mitad de corrección, y que el nombre del alumno nunca llega a la IA;
- el formato de la llamada real a la API de Resend;
- el filtro de LaTeX con más de 25 intentos de ataque (`\write18`, `\input{/etc/passwd}`, `^^5c`, `\csname`...).

El test de compilación real se ejecuta solo si hay `latexmk` instalado. En la imagen Docker se ejecuta siempre en el build (`python -m app.selfcheck`).

**Probar la IA con tus PDF reales**, sin pasar por la web, para afinar el prompt:

```bash
python scripts/probar_correccion.py enunciado.pdf solucion.pdf --titulo "Derivadas" --indicaciones "sé breve"
# sin LaTeX en tu equipo: añade --sin-compilar (guarda solo el .tex)
```

**Con Docker** (opcional, si lo tienes instalado):

```bash
docker build -t correcciones .
docker run --env-file .env -p 8000:8000 correcciones
```

---

## 10. Variables de entorno

| Variable | Obligatoria | Descripción |
|---|---|---|
| `DATABASE_URL` | Sí (en Render) | `mysql+pymysql://usuario:clave@host:3306/bd?charset=utf8mb4` |
| `SUPABASE_URL` / `SUPABASE_KEY` | No | Solo si quieres los PDF en Supabase en vez de en MariaDB |
| `STORAGE` | No | `db` (por defecto con MariaDB), `supabase` o `local` (solo desarrollo) |
| `GEMINI_FALLBACK_MODELS` | No | Modelos de reserva si el principal está saturado |
| `GEMINI_API_KEY` | Sí | Clave de Google AI Studio |
| `GEMINI_MODEL` | No | Por defecto `gemini-3.8-flash` |
| `RESEND_API_KEY` | Recomendada | Sin ella, los correos se simulan |
| `MAIL_FROM` | Con Resend | `Nombre <avisos@tudominio.com>` (dominio verificado) |
| `TEACHER_NOTIFICATION_EMAIL` | Para avisos de entrega | Correo del profesor que recibe un aviso cuando un alumno entrega o sustituye una solución |
| `SECRET_KEY` | Sí | Firma las cookies de sesión (Render la genera) |
| `ADMIN_USER` / `ADMIN_PASSWORD` | Sí | Usuario del profesor. Si cambias la contraseña aquí, se actualiza al reiniciar. |
| `BASE_URL` | No en Render | URL pública que aparece en los correos (por defecto, la de Render) |
| `PRIVACY_CONTROLLER` / `PRIVACY_CONTACT` | Recomendadas | Responsable y contacto en el aviso de privacidad |
| `TIMEZONE` | No | `Europe/Madrid` |
| `MAX_UPLOAD_MB` | No | 20 |
| `LATEX_TIMEOUT` / `LATEX_MAX_RETRIES` | No | 180 s / 3 reintentos |
| `GEMINI_MAX_OUTPUT_TOKENS` / `GEMINI_TIMEOUT` | No | 32768 / 300 s |
| `SIGNED_URL_TTL` | No | Validez de las URLs firmadas: 60 s |
| `SESSION_MAX_AGE` | No | Duración de la sesión: 8 h |
| `WORKER_THREADS` | No | Correcciones simultáneas (1 en el plan gratuito) |
| `BUCKET_ENUNCIADOS` / `BUCKET_ENTREGAS` / `BUCKET_CORRECCIONES` | No | Nombres de los buckets |

---

## 11. Seguridad

- **Contraseñas:** se guardan con bcrypt, con un mínimo de 8 caracteres. El alumno puede cambiar la suya y, al restablecerla, se cierran sus sesiones abiertas.
- **Sesión:**
  - cookie firmada `HttpOnly` y `SameSite=Lax` (y `Secure` con https), que caduca a las 8 horas;
  - al desactivar un alumno o cambiar su contraseña, sus sesiones se invalidan.
- **CSRF:** cada formulario que modifica datos lleva un token ligado a la sesión.
- **Límite de intentos de login:** 5 fallos por usuario o 20 por IP en 15 minutos bloquean temporalmente.
- **Aislamiento entre alumnos:** cada descarga comprueba la propiedad del archivo. Un alumno que pide un recurso ajeno recibe un 404.
  - El alumno no ve su corrección hasta que se envía.
  - El `.tex` solo lo ve el profesor.
- **Subidas:**
  - solo PDF: se comprueban el tipo MIME, la extensión, la cabecera real `%PDF-` y que el archivo se pueda abrir;
  - máximo 20 MB, comprobado también a nivel de servidor (413);
  - se rechazan los PDF protegidos con contraseña.
- **LaTeX** (lo genera una IA que lee PDF de alumnos, así que podría haber *prompt injection*). Hay varias capas de defensa:
  1. un filtro que rechaza `\write18`, `\input`, `\include`, `\openin`/`\openout`, `\read`, `\catcode`, `\csname`, la notación `^^`, primitivas `\pdfobj`/`\pdffiledump`, `\includegraphics`, lectura de tablas desde archivo, paquetes como `minted` o `shellesc`, rutas en `\usepackage`, etc.;
  2. `pdflatex -no-shell-escape` y `openin_any=p` / `openout_any=p`: no se puede leer ni escribir fuera del directorio temporal;
  3. un directorio temporal nuevo en cada compilación, `latexmk -norc`, sin BibTeX y con un tiempo máximo que mata todo el grupo de procesos;
  4. el contenedor se ejecuta con un usuario sin privilegios.
- **IA:** el prompt indica a Gemini que ignore cualquier instrucción que aparezca dentro de los PDF. El profesor revisa siempre antes de enviar.
- **Cabeceras:** CSP estricta (sin JS ni CSS en línea), `X-Frame-Options`, `nosniff` y `Referrer-Policy`.
- **Secretos:** todos vienen de variables de entorno. Usa `.env.example` como plantilla.

---

## 12. Protección de datos (RGPD)

Puede haber **menores**, así que conviene tener en cuenta lo siguiente:
- **Consentimiento:** en España, los menores de 14 años necesitan el consentimiento de su madre, padre o tutor (LOPDGDD, art. 7). Pídelo por escrito al empezar las clases.
- **Información:** la pantalla de login muestra un aviso básico, y el aviso completo está en `/privacidad`. Personalízalo con `PRIVACY_CONTROLLER` y `PRIVACY_CONTACT`.
- **Minimización:**
  - a Gemini **no se le envían ni el nombre ni el correo**. El nombre se inserta en el PDF después, en el servidor.
  - El alumno puede escribir su nombre en la hoja que escanea. Si quieres evitarlo, pídele que no lo haga.
- **Encargados del tratamiento:** Google (Gemini, nivel de pago), Supabase, Render, tu proveedor de MariaDB y Resend. Usa regiones de la UE cuando se pueda (Render Frankfurt, Supabase Central EU) y acepta sus acuerdos de encargo de tratamiento (DPA).
- **Conservación:** al terminar el curso, borra al alumno desde el panel. Se eliminan su cuenta, sus entregas y sus correcciones, también del Storage.

---

## 13. Personalizar

- **Estilo y estructura de las correcciones:** [app/prompts.py](app/prompts.py) contiene el prompt de sistema, el preámbulo LaTeX con las cajas `cajaacierto`, `cajaerror`, `cajaconsejo` y `cajasolucion`, y el prompt de arreglo.
  - Pruébalo con `scripts/probar_correccion.py` antes de desplegar.
- **Aspecto de la web:** [app/static/style.css](app/static/style.css).
- **Texto del correo:** [app/templates/email/](app/templates/email/).

Estructura del proyecto:

```
app/
  main.py          arranque, middlewares y gestión de errores
  config.py        variables de entorno
  db.py, models.py SQLAlchemy (MariaDB/MySQL; SQLite en local)
  security.py      bcrypt, sesión, CSRF, límite de intentos y roles
  storage.py       Supabase Storage (URLs firmadas) / almacenamiento local
  files.py         validación de PDF y gestión de archivos
  jobs.py          encolado (cola en la base de datos)
  worker.py        hilo en segundo plano que procesa la cola
  pipeline.py      Gemini → filtro → latexmk → reintentos → Storage
  ai.py, prompts.py cliente de Gemini y prompts
  latex.py         filtro de seguridad y compilación
  mailer.py        Resend
  selfcheck.py     autocomprobación de LaTeX (se ejecuta en el build)
  routers/         auth, admin (alumnos), tasks, student, files, review
  templates/, static/
tests/             pytest (servicios externos simulados)
scripts/           probar_correccion.py
docs/              schema_mariadb.sql (referencia)
Dockerfile, render.yaml, requirements*.txt, .env.example
```

---

## 14. Solución de problemas

| Síntoma | Causa probable |
|---|---|
| El despliegue falla con «Faltan variables de entorno en Render» | Falta `DATABASE_URL` |
| `Can't connect to MySQL server` / `Access denied` | La BD no acepta conexiones remotas, las IP de Render no están en la lista blanca, la contraseña está mal codificada en la URL o el usuario no tiene permisos sobre la BD |
| Diagnóstico → Almacenamiento con error 400/403 | Has puesto la clave `anon`/*publishable* en vez de la **secreta**, o la URL del proyecto no es correcta |
| Supabase deja de responder tras unos días sin uso | Los proyectos gratuitos se **pausan** tras una semana de inactividad. Reactívalo desde el panel de Supabase |
| La corrección queda en «Error» con 429 o *quota* | Cuota de Gemini agotada. Revisa la facturación en AI Studio y pulsa «Regenerar» |
| «El LaTeX no compiló tras 4 intentos» | Descarga el `.tex` fallido desde la revisión, corrígelo y súbelo, o pulsa «Regenerar» con indicaciones como «simplifica las figuras» |
| El correo falla con 403 | El dominio de `MAIL_FROM` no está verificado en Resend, o usas `onboarding@resend.dev` con un destinatario que no es tu cuenta |
| Los enlaces del correo apuntan a localhost | Falta `BASE_URL`. En Render se usa la URL de Render, pero con un dominio propio debes indicarla |
| Muchos intentos de login fallidos bloquean al profesor | Espera 15 minutos o reinicia el servicio en Render |
