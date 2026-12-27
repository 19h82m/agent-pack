"""Best-effort masking of common credential shapes in text; it cannot find every secret."""
import re

# A credential-like key name: the keyword alone or joined to other words by _ or - (DB_PASSWORD, client-secret).
# Plain words such as "tokens" do not match; names such as token_count do, which is an accepted false positive.
KEY = (r"(?<![A-Za-z0-9])(?:[A-Za-z0-9]+[_-])*"
       r"(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|credentials?)"
       r"(?:[_-][A-Za-z0-9]+)*")
# The two shapes that are almost never anything but a credential; check_memory.py --staged refuses only these in code.
# A key runs to its end marker, which is the first one before any other begin marker. Without it (a quoted marker, a
# key cut short) the key is the rest of the marker's line, the Proc-Type and DEK-Info lines of an encrypted key with
# the blank line after them, and the key lines that follow; the text after that stays (#321). A key line holds one
# run of base64 characters, with any characters but letters and digits around it (an indent, the `-` or `+` of a diff,
# `> ` of a quote, the quotes, comma and escaped line end of a JSON string); the header lines take the same prefix.
# shortcut: a line of one word right after such a key (`Done.`, `- fixed`) is masked with it; give the key lines a
# least length when a text loses a line that way.
PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"(?:(?:(?!-----BEGIN )[\s\S])*?-----END [A-Z ]*PRIVATE KEY-----"
    r"|[^\n]*(?:(?:\n[^\nA-Za-z0-9]*(?:Proc-Type|DEK-Info):[^\n]*)+(?:\n[^\nA-Za-z0-9]*(?=\n))?)?"
    r"(?:\n[^\nA-Za-z0-9]*[A-Za-z0-9][A-Za-z0-9+/=]*(?:\\[nrt]|[^\nA-Za-z0-9+/=])*(?=\n|\Z))*)")
KNOWN_TOKEN = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_\w{20,}|AKIA[0-9A-Z]{16}"
                         r"|xox[abprs]-[A-Za-z0-9-]{10,}|eyJ[\w-]{8,}\.eyJ[\w-]{8,}\.[\w-]{8,}"
                         r"|gl(?:pat|dt|rt)-[A-Za-z0-9_-]{20,}|hf_[A-Za-z0-9]{30,}|npm_[A-Za-z0-9]{36}|AIza[0-9A-Za-z_-]{35})")
# An assignment value that is code, not a secret: a call or subscript of a (dotted) name (KEY.search(...),
# os.environ['X']), a number of up to five digits (token: 16), or a comparison (token == x). A value with no letter or
# digit (`()`, a backtick) is not masked either.
# shortcut: a real secret shaped like name(...) or a short number stays; tighten when such a value shows up.
CODE_VALUE = r"(?:[A-Za-z_][\w.]*[(\[]|\d{1,5}(?![\w.-])|=)"
SECRETS = [
    (PRIVATE_KEY, "[REDACTED PRIVATE KEY]"),
    (KNOWN_TOKEN, "[REDACTED]"),
    (re.compile(r"(?i)(\bauthorization[\"']?\s*:\s*[\"']?(?:bearer|basic|token|digest)\s+)[^\s\"']+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(\bbearer\s+)[A-Za-z0-9._~+/-]{16,}=*"), r"\1[REDACTED]"),
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^\s:/@]+:)[^\s@/]+(@)"), r"\1[REDACTED]\2"),
    (re.compile(rf"(?i)({KEY}[\"']?\s*[:=]\s*)(?!{CODE_VALUE})(\"[^\"]*\"|'[^']*'|[^\s,;}}]*[A-Za-z0-9][^\s,;}}]*)"),
     r"\1[REDACTED]"),
]


def redact(text: str) -> str:
    for pattern, replacement in SECRETS:
        text = pattern.sub(replacement, text)
    return text
