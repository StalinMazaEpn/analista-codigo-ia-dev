# Análista de Código con IA

![alt](./project_banner_ai_checker.jpg)

Un servicio ligero en Python para auditar repositorios Git (con integración de Azure OpenAI). Provee una API REST que inicia análisis de código en segundo plano y permite consultar resultados mediante un `job_id`. Pensado como MVP para integrarlo en pipelines (no bloqueante) y como base para extender almacenamiento y herramientas.

## Resumen rápido
- Framework: FastAPI
- Motor LLM: Azure OpenAI (cliente `AzureOpenAI`)
- Análisis: ejecución de linters/herramientas (ej. flake8, bandit, pylint) por lenguaje
- Persistencia temporal: almacenamiento en memoria (`results_db`)
- Concurrencia: análisis en background (FastAPI BackgroundTasks)
- Logging en `logs/ai_debug.log` y carpetas de ejecución `executions/`

## Requisitos
- Python 3.9+
- Git en PATH
- Herramientas opcionales para análisis instaladas: `flake8`, `bandit`, `pylint`
- Paquetes Python (ej.):
  - fastapi, uvicorn, python-dotenv, openai (o SDK Azure OpenAI), pydantic

![alt](./project_flow.jpg)

Instalación sugerida:
```bash
pip install fastapi uvicorn python-dotenv openai
# instalar linters según necesites:
pip install flake8 bandit pylint
```

## Variables de entorno
Colocar en `.env` o exportar en entorno:
- AZURE_ENDPOINT: URL del endpoint Azure OpenAI
- AZURE_API_KEY: clave de API
- DEPLOYMENT_NAME: nombre del deployment/modelo en Azure
- AZURE_ENDPOINT_VERSION: versión (ej. `2023-10-01-preview`)
- CLEANUP_ON_FINISH: `true`/`false` (si borrar carpeta clonada al terminar)

Ejemplo `.env`:
```
AZURE_ENDPOINT=https://mi-endpoint.openai.azure.com
AZURE_API_KEY=xxxx
DEPLOYMENT_NAME=mi-deployment
AZURE_ENDPOINT_VERSION=2023-10-01-preview
CLEANUP_ON_FINISH=true
```

## Cómo funciona (resumen del flujo en main.py)
1. Se recibe un POST `/audit` con datos: `git_url`, `pat`, `branch` (opcional), `project_name`, `language`.
2. Se crea un `job_id` y se marca el trabajo como `IN_PROGRESS`.
3. El análisis se ejecuta en background:
   - Clona el repo usando el PAT (se inserta en la URL temporalmente).
   - Ejecuta las herramientas configuradas en `ToolRegistry` (por defecto: flake8, bandit, pylint para Python).
   - Guarda los reportes (archivos) y concatena la información en un prompt.
   - Llama al modelo Azure OpenAI (`client.chat.completions.create`) pidiendo respuesta estricta en JSON.
   - Guarda el resultado en `results_db[job_id]` como `COMPLETED` con la salida JSON, o `FAILED` con el error y traceback.
4. Si `CLEANUP_ON_FINISH=true`, borra la carpeta temporal del repo.

Se generan además archivos en el repo clonado:
- `analisis_ia.json` — salida del LLM
- `prompt_analisis.txt` — prompt usado

## Endpoints
- POST `/audit`  
  Body JSON: { git_url, pat, branch, project_name, language }  
  Respuesta: { job_id, message, check_status_at } (consulta asincrónica)

- GET `/status/{job_id}`  
  Devuelve estado: `IN_PROGRESS` / `COMPLETED` / `FAILED` y `output` o `error`.

- GET `/tools`  
  Lista lenguajes y herramientas soportadas.

- GET `/tools/{language}`  
  Info pública de herramientas disponibles para un lenguaje.

## Uso local
Arrancar servidor:
```bash
python main.py
# o para autoreload:
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

Ejemplo de petición:
```bash
curl -X POST 'http://localhost:8000/audit' \
  -H 'Content-Type: application/json' \
  -d '{
    "git_url": "https://dev.azure.com/your_org/project/_git/repo",
    "pat": "PERSONAL_ACCESS_TOKEN",
    "branch": "main",
    "project_name": "mi-proyecto",
    "language": "python"
  }'
```

Consultar estado:
```bash
curl 'http://localhost:8000/status/<job_id>'
```