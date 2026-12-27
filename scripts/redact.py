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
# the line without letters after them, and the key lines that follow; the text after that stays (#321). A key line is
# one of two: a line with 20 base64 characters in a row anywhere in it, whatever stands around them (an indent, the
# sign of a diff, a quote, a JSON string, a `+` that joins strings, a line number, a file name, a time), or a shorter
# line that holds one such run and no other letter or digit (the last line of a key, a fixture). An escaped line end
# or slash (`\n`, `\/`) counts as a character of the run, and may follow it among the characters after it.
# shortcut: a line right after such a key is masked with it when it is one word (`Done.`, `- fixed`) or holds a run
# of 20 (a hash, a long path), and a last key line under 20 characters stays when a number or word stands beside it;
# raise or lower KEY_RUN when a text loses a line, or a key keeps one, that way.
KEY_RUN = 20
_KEY_CHAR = r"(?:[A-Za-z0-9+/=]|\\{1,4}[nrt/])"
PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"(?:(?:(?!-----BEGIN )[\s\S])*?-----END [A-Z ]*PRIVATE KEY-----"
    r"|[^\n]*(?:(?:\n[^\n]*?(?:Proc-Type|DEK-Info):[^\n]*)+(?:\n[^\nA-Za-z]*(?=\n))?)?"
    rf"(?:\n(?:[^\n]*?{_KEY_CHAR}{{{KEY_RUN}}}[^\n]*"
    rf"|[^\nA-Za-z0-9]*[A-Za-z0-9]{_KEY_CHAR}*(?:\\{{1,4}}[nrt/]|[^\nA-Za-z0-9+/=])*(?=\n|\Z)))*)")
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
