"""Compatibility imports for the single price table and its helpers."""

import sys

from model_routing import prices
from model_routing.prices import (
    OUTPUT, PRICES_OF, Price, candidate, count, estimate, long_prompt, price, tier, tokens, worst,
    _CURRENT, _EARLIER, _IDS, _LONG_PROMPT, _MODELS, _PRICES, _WEB, _bare, _family, _full_name,
)

# Replacing a historical table must also affect the functions that read it.
sys.modules[__name__] = prices
