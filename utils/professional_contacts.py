"""Published directory contact filters; no contact data or schema is changed.

Phone/email/explicit WhatsApp mirror the existing rendered link guards. Website
is deliberately "listed": ECMAScript-trim plus an actual HTTPS prefix, not a
claim that WHATWG parsing, reachability or delivery succeeds. Keep this contract
aligned with the shared professional-contact-channels.json fixture.
"""
from typing import Literal

from sqlalchemy import case, false, func, not_, or_, true

ContactChannel = Literal["", "phone", "email", "whatsapp", "website", "no_contact"]

# ECMAScript WhiteSpace + LineTerminator codepoints (String.trim and /\s/).
# An explicit set avoids PostgreSQL's locale-dependent POSIX whitespace rules.
JS_WHITESPACE = "\u0009\u000a\u000b\u000c\u000d\u0020\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
NUMBER_PATTERN = r"\A\+[1-9][0-9]{6,14}\Z"
EMAIL_PART = "[^" + JS_WHITESPACE + "@?&#]+"
EMAIL_PATTERN = r"\A" + EMAIL_PART + "@" + EMAIL_PART + r"\." + EMAIL_PART + r"\Z"


def _published_string(published, field):
    item = published[field]
    return case((func.jsonb_typeof(item) == "string", item.astext), else_="").collate("C")


def professional_contact_expression(published, channel: ContactChannel):
    """One two-valued SQL predicate shared by list/count/map before pagination."""
    if channel == "":
        return true()
    if channel not in ("phone", "email", "whatsapp", "website", "no_contact"):
        raise ValueError("Unknown professional contact channel")

    def number(field):
        # Match JS value.replace(/[ ()-]/g, '') exactly; do not trim other chars.
        raw = func.regexp_replace(_published_string(published, field), r"[ ()-]", "", "g")
        return func.coalesce(raw.bool_op("~")(NUMBER_PATTERN), false())

    predicates = {
        "phone": number("public_phone"),
        "email": func.coalesce(_published_string(published, "public_email").bool_op("~")(EMAIL_PATTERN), false()),
        "whatsapp": number("public_whatsapp"),
        "website": func.coalesce(func.btrim(_published_string(published, "website_url"), JS_WHITESPACE)
                                 .bool_op("~")(r"\A[Hh][Tt][Tt][Pp][Ss]://"), false()),
    }
    return not_(or_(*predicates.values())) if channel == "no_contact" else predicates[channel]
