from fastapi import FastAPI, BackgroundTasks
from pydantic import BaseModel
import os, subprocess, json, uuid
import shutil
from openai import AzureOpenAI
import traceback
from pathlib import Path
from dotenv import load_dotenv

# Cargar variables de entorno desde .env
load_dotenv()

# Configuración del logger
import logging
from logging.handlers import TimedRotatingFileHandler

# Crear carpeta logs si no existe
log_dir = 'logs'
if not os.path.exists(log_dir):
    os.makedirs(log_dir)

# Crear carpeta executions si no existe
log_dir = 'executions'
if not os.path.exists(log_dir):
    os.makedirs(log_dir)
    
# Configurar el logger con rotación diaria
handler = TimedRotatingFileHandler(
    filename='logs/ai_debug.log',
    when='midnight',  # Rota a medianoche
    interval=1,       # Cada 1 día
    backupCount=7     # Guarda últimos 7 días
)
formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s')
handler.setFormatter(formatter)
logger = logging.getLogger()
logger.setLevel(logging.INFO)
logger.addHandler(handler)

# Crear la aplicación FastAPI
app = FastAPI(title="AI Architecture Auditor MVP")

AZURE_ENDPOINT = os.environ.get("AZURE_ENDPOINT")
AZURE_API_KEY = os.environ.get("AZURE_API_KEY")
DEPLOYMENT_NAME = os.environ.get("DEPLOYMENT_NAME")
AZURE_ENDPOINT_VERSION = os.environ.get("AZURE_ENDPOINT_VERSION")
CLEANUP_ON_FINISH = os.environ.get("CLEANUP_ON_FINISH", "true").lower() == "true"

# Obtener el entorno actual
env = os.environ.copy()

# Diccionario simple en memoria para guardar resultados (en lugar de SQL por ahora)
results_db = {}

# --- MODELO DE DATOS ---
class AuditRequest(BaseModel):
    git_url: str  # URL sin el PAT
    pat: str      # Personal Access Token
    branch: str = "main"
    project_name: str
    language: str

# --- SISTEMA DE HERRAMIENTAS TIPO MCP ---
class ToolRegistry:
    def __init__(self):
        self.tools = {
            "python": {
                "linter": {
                    "name": "flake8",
                    "command": ["flake8", "{path}", "--format=json"],
                    "output_file": "{path}/flake8_report.json",
                    "description": "Python style guide enforcement"
                },
                "security": {
                    "name": "bandit",
                    "command": ["bandit", "-r", "{path}", "-l", "-f", "xml"],
                    "output_file": "{path}/bandit_report.xml",
                    "description": "Python security linter"
                },
                "quality": {
                    "name": "pylint",
                    "command": ["pylint", "{path}", "--output-format=text"],
                    "output_file": "{path}/pylint_report.json",
                    "description": "Python code quality checker"
                }
            }
        }
    
    def is_supported(self, language: str) -> bool:
        """Verificar si un lenguaje es soportado"""
        return language.lower() in self.tools

    def get_tools(self, language: str):
        """Obtener herramientas disponibles para un lenguaje"""
        tools = self.tools.get(language.lower())
        if not tools:
            return {}
        
        # Filtrar solo información no sensible
        public_info = {}
        for category, tool_config in tools.items():
            public_info[category] = {
                "name": tool_config.get("name"),
                "description": tool_config.get("description")
            }
        
        return public_info
    
    def get_supported_languages(self) -> list:
        """Obtener lista de lenguajes soportados"""
        supported = []
        
        for language, tools in self.tools.items():
            language_info = {
                "language": language,
                "tools": {}
            }
            
            # Agregar solo info pública de cada herramienta
            for category, tool_config in tools.items():
                language_info["tools"][category] = {
                    "name": tool_config.get("name"),
                    "description": tool_config.get("description")
                }
            
            supported.append(language_info)
        
        return supported

# Instancia global del registro de herramientas
tool_registry = ToolRegistry()

# --- CONFIGURACIÓN AZURE AI ---
client = AzureOpenAI(
    azure_endpoint=AZURE_ENDPOINT, 
    api_key=AZURE_API_KEY,  
    api_version=AZURE_ENDPOINT_VERSION
)
def execute_command(command_list):
    file_content = ''
    try:
        with subprocess.Popen(
            command_list, 
            stdout=subprocess.PIPE, 
            stderr=subprocess.PIPE, 
            text=True,
            env=env
        ) as proc:
            # Leemos línea por línea conforme van saliendo
            for linea in proc.stdout:
                # Aquí puedes procesar cada error individualmente
                file_content+= linea.strip()
            
            # Capturamos errores si hubo alguno
            errores = proc.stderr.read()
            if errores:
                file_content =''
            return file_content
    except FileNotFoundError:
        return "Error: Herramienta no instalada en el sistema."
    
def execute_command_with_output_file(command_list, output_file):
    try:
        # Abrir el archivo de salida
        with open(output_file, 'w', encoding='utf-8') as f:
            # Ejecutar el proceso redirigiendo stdout al archivo
            with subprocess.Popen(
                command_list,
                stdout=f,              # stdout va directo al archivo
                stderr=subprocess.PIPE,
                text=True,
                env=env
            ) as proc:
                # Esperar a que termine y capturar stderr
                _, stderr = proc.communicate()
                exit_code = proc.returncode
        
        result = {
            'success': exit_code == 0,
            'exit_code': exit_code,
            'stderr': stderr,
            'output_file': output_file,
            'content': ''
        }
        
        logger.info(f"Reporte guardado en: {output_file}")

        with open(output_file, 'r', encoding="UTF-8") as f:
            content = f.read()
            result['content'] = content        
        return result
    except FileNotFoundError:
        logger.info("Error: pylint no está instalado o no está en el PATH")
        return {'success': False, 'error': 'pylint not found', 'content': ''}
    
    except PermissionError:
        logger.info(f"Error: No hay permisos para escribir en %s", output_file)
        return {'success': False, 'error': 'permission denied', 'content': ''}
    
    except Exception as e:
        logger.info(f"Error inesperado: %s", e)
        return {'success': False, 'error': str(e), 'content': ''}

def save_log_text_tofile(contenido: str, ruta: str) -> str:
    """
    Guarda contenido de texto en un archivo.
    
    Args:
        contenido: Texto a guardar
        ruta: Ruta del archivo donde guardar
        
    Returns:
        str: Ruta del archivo guardado
    """
    try:
        os.makedirs(os.path.dirname(ruta), exist_ok=True)
        with open(ruta, 'w', encoding='utf-8') as archivo:
            archivo.write(contenido)
        return ruta
    except Exception as e:
        logger.error(f"Error guardando archivo {ruta}: {str(e)}")
        return ""

# Función para optimizar el prompt
def prompt_optimize(prompt: str):
    """
    Limpia el prompt manteniendo estructura pero quitando espacios innecesarios
    """
    # Quita espacios al inicio/fin de cada línea
    lineas = [line.strip() for line in prompt.split('\n')]
    # Quita líneas vacías
    lineas = [line for line in lineas if line]
    # Une con saltos de línea
    return '\n'.join(lineas)

def run_full_audit(job_id: str, data: AuditRequest):
    repo_path = f"./executions/temp_{job_id}"
    repo_result = ""
    try:
        # Verificar si el lenguaje es soportado
        if data.language is None or data.language.strip() == "":
            raise Exception("El campo 'language' es obligatorio.")

        if not tool_registry.is_supported(data.language):
            raise Exception(f"Lenguaje '{data.language}' no soportado. Lenguajes disponibles: {', '.join(tool_registry.get_supported_languages())}")
        
        # 1. Clonar (usando el PAT de forma segura)
        if os.path.exists(repo_path):
            shutil.rmtree(repo_path, ignore_errors=True)
        
        # Clonado con .run para mayor control
        clone_proc = subprocess.run(
            ["git", "clone", "--depth", "2", data.git_url.replace("https://", f"https://{data.pat}@"), repo_path],
            capture_output=True, text=True
        )
        
        if clone_proc.returncode != 0:
            raise Exception(f"Error en Git Clone: {clone_proc.stderr}")

        # 2. Análisis con herramientas específicas del lenguaje
        tools = tool_registry.get_tools(data.language)
        analysis_results = {}
        
        for tool_type, tool_config in tools.items():
            command_list = [cmd.replace("{path}", repo_path) for cmd in tool_config["command"]]
            output_file = tool_config.get("output_file", None)
            if output_file:
                output_file = output_file.replace("{path}", repo_path)
            
            result = execute_command_with_output_file(
                command_list,
                output_file
            )
            analysis_results[tool_type] = {
                "tool": tool_config["name"],
                "description": tool_config["description"],
                "output": result['content'] if 'content' in result else result.get('', '')
            }

        # Extraer archivos según el lenguaje
        file_extensions = {
            "python": "*.py",
            "javascript": ["*.js", "*.ts", "*.jsx", "*.tsx"],
            "java": "*.java"
        }
        
        extensions = file_extensions.get(data.language.lower(), "*")
        if isinstance(extensions, str):
            archivos_analizados_str = [f.name for f in Path(repo_path).rglob(extensions)]
        else:
            archivos_analizados_str = []
            for ext in extensions:
                archivos_analizados_str.extend([f.name for f in Path(repo_path).rglob(ext)])
        
        # Prompt al LLM adaptado al lenguaje
        language_prompts = {
            "python": "Eres un Auditor de Código Python Automatizado. Tu objetivo es evaluar archivos de Python y devolver un informe.",
            "javascript": "Eres un Auditor de Código JavaScript/TypeScript Automatizado. Tu objetivo es evaluar archivos de JavaScript/TypeScript y devolver un informe.",
            "java": "Eres un Auditor de Código Java Automatizado. Tu objetivo es evaluar archivos de Java y devolver un informe."
        }
        
        system_prompt = f"""
        {language_prompts.get(data.language.lower(), "Eres un Auditor de Código Automatizado. Tu objetivo es evaluar archivos y devolver un informe.")}
        
        Criterios de evaluación:
        - Umbral de Aprobación: 75%.
        - Estándares: Basado en resultados de las herramientas de análisis estático.
        - Para cada archivo en la lista siguiente: "{archivos_analizados_str}", verifica si cumple con los estándares de nombrado del lenguaje. Si no cumple, explicame como cumplirlo.
        - Acción sugerida: Si el resultado es < 75%, REFACTORIZAR Y DECIRME QUE REFACTORIZAR O CORREGIR. Si no, APROBADO Y DECIRME QUE PUEDO MEJORAR PARA LLEGAR AL 100%;

        Responde de forma técnica y concisa. Yo te proporciono los siguientes datos que debes tomar en cuenta:

        DATOS TÉCNICOS:
        """
        
        # Agregar resultados de cada herramienta al prompt
        for tool_type, result in analysis_results.items():
            system_prompt += f"\n{result['tool'].upper()} ({result['description']}):\n{result['output']}\n"
        
        system_prompt += f"""
        
        # INSTRUCCIÓN ADICIONAL:
        # - Crea la tabla comparativa. Si un archivo no aparece en los reportes de error, asume Estándares: 100%.
        # - Calcula el % de Comentarios basándote en la densidad de documentación.
        # - Para la 'Acción sugerida', sé muy específico (ej: 'Reducir nesting en función X', 'Eliminar secreto en línea Y').
        # - Devuelve únicamente un objeto JSON con esta estructura exacta:
        #     {{
        #     "language": "{data.language}",
        #     "tools_used": {[tool['tool'] for tool in analysis_results.values()]},
        #     "files": [
        #         {{
        #         "name": "nombre_del_archivo",
        #         "standards": 90,
        #         "naming_compliant": true,
        #         "naming_suggestion": "Si no cumple, sugerir nuevo nombre",
        #         "verdict": "APROBADO, REPROBADO o REFACTORIZAR",
        #         "suggestion": "Breve texto de acción"
        #         }}
        #     ]
        #     }}
        # """
        # Optimizar el prompt
        prompt = prompt_optimize(system_prompt)
        response = client.chat.completions.create(
            model=DEPLOYMENT_NAME,
            messages=[{"role": "system", "content": "Eres un auditor senior. Solo respondes JSON."},
                      {"role": "user", "content": prompt}],
            response_format={ "type": "json_object" }
        )

        results_db[job_id] = {
            "status": "COMPLETED",
            "output": json.loads(response.choices[0].message.content)
        }
        logger.info(f"Análisis completado para el ID: %s", job_id)

        # Log análisis de IA en archivos
        with open(os.path.join(repo_path, "analisis_ia.json"), 'w', encoding='utf-8') as f:
            json.dump(
                json.loads(response.choices[0].message.content),
                f, indent=4
            )
        # Guardar prompt utilizado
        with open(os.path.join(repo_path, "prompt_analisis.txt"), 'w', encoding='utf-8') as archivo:
            archivo.write(prompt)

    except Exception as e:
        full_trace = traceback.format_exc()
        results_db[job_id] = {
                "status": "FAILED",
                "error": str(e),
                "traceback": full_trace
            }
        logging.info(f"Error detallado:\n{full_trace}")
    finally:
        if CLEANUP_ON_FINISH:
            if os.path.exists(repo_path):
                shutil.rmtree(repo_path, ignore_errors=True)
            if os.path.isdir(repo_path):
                shutil.rmtree(repo_path, ignore_errors=True)

# Ejecutar análisis completo
@app.post("/audit")
async def start_audit(request: AuditRequest, background_tasks: BackgroundTasks):
    job_id = str(uuid.uuid4())[:8]
    results_db[job_id] = {"status": "IN_PROGRESS"}
    
    # Ejecutamos el análisis en segundo plano
    background_tasks.add_task(run_full_audit, job_id, request)
    
    return {"job_id": job_id, "message": "Análisis iniciado", "check_status_at": f"/status/{job_id}"}

# Obtener estado del análisis
@app.get("/status/{job_id}")
async def get_status(job_id: str):
    return results_db.get(job_id, {"error": "Job no encontrado"})

# Obtener lenguajes y herramientas soportadas
@app.get("/tools")
async def get_supported_tools():
    """Obtener lista de lenguajes y herramientas soportadas"""
    return {
        "supported_languages": tool_registry.get_supported_languages()
    }

# Obtener herramientas para un lenguaje específico
@app.get("/tools/{language}")
async def get_language_tools(language: str):
    """Obtener herramientas disponibles para un lenguaje específico"""
    tools = tool_registry.get_tools(language)
    if not tools:
        return {"error": f"Lenguaje '{language}' no soportado"}
    return {"language": language, "tools": tools}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)