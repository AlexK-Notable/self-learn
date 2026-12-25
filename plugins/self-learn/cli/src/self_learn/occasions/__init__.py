"""Occasions: the moments a lesson's situation came up."""

#: How each kind of session this package starts begins, in its prompt and in
#: its instructions. `miner.SELF_PROMPT_HEADERS` carries them, so neither the
#: miner nor `pieces` ever reads these sessions as work.
READER_OPENING = "You are self-learn's nightly reader of finished work."
CHECKER_OPENING = "You are self-learn's second look at a finding."
#: The weekly search adds its own here.
SESSION_OPENINGS = (READER_OPENING, CHECKER_OPENING)
