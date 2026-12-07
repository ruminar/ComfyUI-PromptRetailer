"""ComfyUI adapters. The sampler never reads files after a job starts."""

from dataclasses import asdict, replace
import json
import logging
from pathlib import Path

from .definition import DefinitionError, valid_profile_id
from .engine import Result, diagnostic, draw
from .storage import DefinitionStore, JobSnapshots, VocabularyStore


LOGGER = logging.getLogger(__name__)
DATA = Path(__file__).parent / "data"
JOBS = JobSnapshots(DefinitionStore(DATA / "definitions"))
VOCABULARY = VocabularyStore(DATA / "observed_prompts.json")
RESULT_TYPE = "PROMPT_RETAILER_RESULT"
CATEGORY = "PromptRetailer"

try:
    from comfy_execution.cache_provider import CacheProvider, register_cache_provider
    from comfy_execution.utils import get_executing_context
except ImportError:
    get_executing_context = None
else:
    class _DefinitionLifecycle(CacheProvider):
        async def on_lookup(self, context):
            return None

        async def on_store(self, context, value):
            return None

        def should_cache(self, context, value=None):
            return False

        def on_prompt_start(self, prompt_id):
            JOBS.start(prompt_id)

        def on_prompt_end(self, prompt_id):
            JOBS.end(prompt_id)

    register_cache_provider(_DefinitionLifecycle())


def _diagnostics_json(result):
    entries = list(result.diagnostics)
    version = dict(zip(("profile_id", "updated_at", "sha256"), result.definition))
    return json.dumps(
        {"definition": version or None, "selections": [asdict(item) for item in result.selections],
         "suppressed": result.suppressed, "diagnostics": entries},
        ensure_ascii=False,
    )


class PromptRetailerEngine:
    CATEGORY = CATEGORY
    FUNCTION = "pick"
    INPUT_IS_LIST = True
    RETURN_TYPES = (RESULT_TYPE, "STRING", "STRING")
    RETURN_NAMES = ("result", "external_raw", "diagnostics")

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "profile_id": ("STRING", {"default": "anima_example", "dynamicPrompts": False}),
                "mode": (["continue", "strict"],),
            },
            "optional": {"external": ("STRING", {"forceInput": True})},
        }

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        return float("NaN")

    def pick(self, profile_id, mode, external=None):
        external = [""] if external is None or external == [None] else external
        if len(profile_id) != 1 or len(mode) != 1 or len(external) != 1:
            raise ValueError("PromptRetailer accepts one profile, mode, and external STRING per job.")
        name, setting, raw = profile_id[0], mode[0], external[0]
        context = get_executing_context() if get_executing_context else None
        snapshot = JOBS.get(context.prompt_id) if context else None
        if not valid_profile_id(name):
            result = Result(setting, diagnostics=(diagnostic("INVALID_PROFILE_ID"),))
        elif snapshot is None:
            result = Result(setting, diagnostics=(diagnostic(
                "SNAPSHOT_UNAVAILABLE", message="This ComfyUI execution did not supply a job-start snapshot.",
            ),))
        else:
            entry = snapshot.get(name)
            notes = (diagnostic(entry.code, message=entry.message, using_previous=entry.definition is not None),) if entry.code else ()
            if entry.definition is None:
                result = Result(setting, diagnostics=notes)
            elif setting == "strict" and notes:
                result = Result(setting, diagnostics=notes,
                                definition=(entry.definition.profile_id, entry.definition.updated_at, entry.definition.digest))
            else:
                result = draw(entry.definition, raw, mode=setting, initial_diagnostics=notes)
        try:
            VOCABULARY.collect(raw)
        except (OSError, DefinitionError, UnicodeError) as error:
            result = replace(result, diagnostics=(*result.diagnostics, diagnostic("VOCAB_WRITE_FAILED", message=str(error))))
        summary = _diagnostics_json(result)
        if setting == "strict" and any(entry["code"] != "VOCAB_WRITE_FAILED" for entry in result.diagnostics):
            raise ValueError(summary)
        return {"ui": {"prompt_retailer_status": [summary]}, "result": (result, raw, summary)}


class PromptRetailerSelector:
    CATEGORY = CATEGORY
    FUNCTION = "select"
    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("prompt_addition",)

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "result": (RESULT_TYPE,),
            "category_id": ("STRING", {"default": "location", "dynamicPrompts": False}),
        }}

    def select(self, result, category_id):
        outputs = dict(result.outputs)
        if result.definition and category_id not in outputs:
            message = f"UNKNOWN_CATEGORY: {category_id}"
            if result.mode == "strict":
                raise ValueError(message)
            LOGGER.warning(message)
            return {"ui": {"prompt_retailer_status": [message]}, "result": ("",)}
        return {"ui": {"prompt_retailer_status": [""]}, "result": (outputs.get(category_id, ""),)}
