"""The model of the user, learned on purpose (S-253, 02 §3a.14).

``words``     what the person typed, with what they were answering
``moments``   the ones that show something about them (the evidence)
``reader``    the session that finds those moments
``framing``   a decision put in words without having seen the answer
``foresight`` guessing their decisions before learning from them
``distil``    the session that turns the evidence into beliefs and principles
``links``     which principles each conclusion goes with
``view``      the model as agents read it
``page``      the person's own page: the read behind it and what they can do
``job``       the nightly run

It is a model of a person, not a rule set: every belief keeps the words and
the situation it came from, the times it did not hold, and gives way the
moment the person says something else.
"""
