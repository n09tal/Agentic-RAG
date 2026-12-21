from google import genai
from google.genai import types
from pydantic import BaseModel, SecretStr

from backend.config import Settings


# Brief server errors are worth another try. 429 is not: the daily quota does not come back within seconds.
RETRY = types.HttpRetryOptions(attempts=3, initial_delay=1, max_delay=5, http_status_codes=[408, 500, 502, 503, 504])


class MissingApiKeyError(RuntimeError):
    pass


def require_key(key: SecretStr | None, env_name: str) -> str:
    if key is None or not key.get_secret_value():
        raise MissingApiKeyError(f"{env_name} is not set. Add it to .env (see .env.example).")
    return key.get_secret_value()


def gemini_client(settings: Settings) -> genai.Client:
    return genai.Client(api_key=require_key(settings.gemini_api_key, "GEMINI_API_KEY"))


def generate_text(settings: Settings, prompt: str) -> str:
    with gemini_client(settings) as client:
        response = client.models.generate_content(model=settings.gemini_model, contents=prompt)
    return response.text or ""


def generate_json[T: BaseModel](settings: Settings, prompt: str, schema: type[T]) -> T:
    """Ask for JSON that follows `schema` and parse it; raises pydantic.ValidationError if it does not."""
    with gemini_client(settings) as client:
        response = client.models.generate_content(
            model=settings.gemini_model,
            contents=prompt,
            config=types.GenerateContentConfig(response_mime_type="application/json", response_schema=schema),
        )
    return schema.model_validate_json(response.text or "")


async def generate_with_tools(settings: Settings, system: str, messages: list[types.Content],
                              tools: list[types.FunctionDeclaration], may_call_tools: bool) -> types.Content:
    """Let Gemini ask for tools or answer. Returns its whole message: the next request must include it unchanged."""
    mode = types.FunctionCallingConfigMode.AUTO if may_call_tools else types.FunctionCallingConfigMode.NONE
    config = types.GenerateContentConfig(
        system_instruction=system,
        tools=[types.Tool(function_declarations=tools)],
        tool_config=types.ToolConfig(function_calling_config=types.FunctionCallingConfig(mode=mode)),
        http_options=types.HttpOptions(timeout=round(settings.model_timeout_seconds * 1000), retry_options=RETRY),
    )
    client = gemini_client(settings)
    async with client.aio as async_client:
        response = await async_client.models.generate_content(
            model=settings.gemini_model, contents=messages, config=config
        )
    message = response.candidates[0].content if response.candidates else None
    return message or types.Content(role="model", parts=[])


def format_query(question: str) -> str:
    return f"task: question answering | query: {question}"


def format_document(text: str, title: str | None = None) -> str:
    return f"title: {title or 'none'} | text: {text}"


def embed_texts(settings: Settings, texts: list[str]) -> list[list[float]]:
    with gemini_client(settings) as client:
        response = client.models.embed_content(
            model=settings.embedding_model,
            contents=[types.Content(parts=[types.Part(text=text)]) for text in texts],
            config=types.EmbedContentConfig(output_dimensionality=settings.embedding_dimensions),
        )
    return [embedding.values for embedding in response.embeddings]
