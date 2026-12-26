"""One place for every Gemini model name the app uses.

Google retires models regularly. When that happens, change the names here, or
set the matching environment variable, and nothing else needs to be touched.
"""
import os

ASTRO_MODEL_MAP: dict[str, str] = {
    "nova": os.getenv("GEMINI_MODEL_NOVA", "gemini-3.5-flash-lite"),   # fast, lightweight
    "pulsar": os.getenv("GEMINI_MODEL_PULSAR", "gemini-3.6-flash"),    # balanced
    "quasar": os.getenv("GEMINI_MODEL_QUASAR", "gemini-3.8-flash"),    # deepest reasoning
}
DEFAULT_ASTRO_MODEL = "nova"

# Tried in order when the chosen model is busy, over quota or unavailable.
FALLBACK_MODELS: list[str] = list(dict.fromkeys(ASTRO_MODEL_MAP.values()))

# Used for OCR and for extracting the knowledge graph.
OCR_MODELS = FALLBACK_MODELS
GRAPH_MODELS = FALLBACK_MODELS
