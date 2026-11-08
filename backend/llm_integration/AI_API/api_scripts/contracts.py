from enum import Enum
from typing import TypedDict, get_type_hints

# KNOB moddeg.levels: the five rewrite levels; values are what the CLI and API accept
class MOD_DEG(Enum):
    LOW         = "low"
    MID_LOW     = "medium-low"
    MEDIUM      = "medium"
    MID_HIGH    = "medium-high"
    HIGH        = "high"

class LLM_I(TypedDict):
    full_resume:str
    placeholders:dict[str, str]
    mod_deg:MOD_DEG
    faux:bool
    job_posting:str
    acc:str

class LLM_O(TypedDict):
    """First tailoring call's reply (schema: LLM_CALL.build_response_schema)."""
    placeholders: dict[str, str]
    key_words_identified: list[str]
    changes_summary: str


class RETRY_O(TypedDict):
    """Page-fit retry reply after LLM_CALL merges the edits (schema:
    LLM_CALL.build_retry_schema). ``placeholders`` is the full merged map."""
    placeholders: dict[str, str]
    edits: list[dict]
    changes_summary: str

def get_mod_deg_str()->str:
    a   = "MOD_DEG(Enum):\n"
    b   = "\n".join(f"{m.name} = '{m.value}'" for m in MOD_DEG)
    c   = "\n"    
    return a+b+c

def get_LLM_I_str() -> str:    
    hints = get_type_hints(LLM_I)
    a   = "LLM_I(TypedDict):\n"
    b   = "\n".join(f"{k}: {hints[k].__name__}" for k in hints)
    c   = "\n"
    return a+b+c

def get_LLM_O_str() -> str:    
    hints = get_type_hints(LLM_O)
    a   = "LLM_O(TypedDict):\n"
    b   = "\n".join(f"{k}: {hints[k].__name__}" for k in hints)
    c   = "\n"
    return a+b+c