"""The parcel-mail reading engine (fork, 2026-12-15): a small generic engine driven by layout
descriptors, so a courier changing its mail template is a data edit, not a code change.

- `parcel_layouts.json` (shipped next to this file) holds one descriptor per courier and mail type:
  how to recognise the mail (`match`), what kind of mail it is (`kinds`, first rule that hits),
  which fields a kind needs (`required`), and how to read each field (`fields`: label synonyms and a
  value strategy — `same_line`, `next_nonblank`, `label_block`, `regex`, `first_of` — plus a
  `constraint` and `clean` steps).
- `<home>/redde-push/parcel_layouts.json`, if present, is merged on top by descriptor `id` (a
  descriptor there replaces the shipped one with the same id, a new id adds one). It is re-read
  whenever it changes. A descriptor that fails the schema is skipped and the shipped one stays; a
  file that doesn't parse is ignored whole. `problems` says which, for `/redde-push parcels status`.
- `parcel_fixtures.json` (shipped) and `<home>/redde-push/parcel_fixtures.json` (added by
  self-repair, or by hand) are mails with their expected reading: `selftest` runs them all.

Nothing here knows a courier by name: couriers, labels, markers and date formats are all data.
Safety rules that hold for every descriptor: a code is only ever text found in the mail (checked
again after cleaning), never equal to a parcel/order id of the same mail, never on a line the
descriptor marks as a doorstep PIN; descriptors cannot carry constant values for codes.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from email.utils import parseaddr
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).resolve().parent
SHIPPED_FILE = HERE / "parcel_layouts.json"
SHIPPED_FIXTURES = HERE / "parcel_fixtures.json"
OVERRIDE_FILE = "parcel_layouts.json"          # in <home>/redde-push/
USER_FIXTURES = "parcel_fixtures.json"         # in <home>/redde-push/

KINDS = ("ready", "ready_unpaid", "waiting", "collected", "home_delivery")
FIELDS = ("sender", "item", "locker", "address", "note", "code", "auth_code", "cod", "deadline", "planned",
          "parcel_id", "other_ids", "coords")
STRATEGIES = ("same_line", "next_nonblank", "label_block", "regex", "first_of")
CONSTRAINTS = ("code", "money", "date", "id", "text", "coords")
CLEANERS = ("hu_address", "period", "capitalize")
CODE_FIELDS = ("code", "auth_code")
MAX_PATTERN = 400
MAX_LIST = 60

# ---- time ---------------------------------------------------------------------------------------

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("Europe/Budapest")
except Exception:      # no tz database on the host: the EU rule for Central European Time
    TZ = None


def _last_sunday(year: int, month: int) -> date:
    d = date(year, month + 1, 1) - timedelta(days=1) if month < 12 else date(year, 12, 31)
    return d - timedelta(days=(d.weekday() + 1) % 7)


def _cet_offset(naive_utc: datetime) -> timedelta:
    y = naive_utc.year
    start = datetime.combine(_last_sunday(y, 3), datetime.min.time()) + timedelta(hours=1)
    end = datetime.combine(_last_sunday(y, 10), datetime.min.time()) + timedelta(hours=1)
    return timedelta(hours=2 if start <= naive_utc < end else 1)


def local_ts(dt: datetime) -> float:
    """A naive Budapest wall time as a timestamp."""
    if TZ is not None:
        return dt.replace(tzinfo=TZ).timestamp()
    guess = dt - timedelta(hours=1)
    return (dt - _cet_offset(guess)).replace(tzinfo=timezone.utc).timestamp()


def local_dt(ts: float) -> datetime:
    """A timestamp as a naive Budapest wall time."""
    if TZ is not None:
        return datetime.fromtimestamp(ts, TZ).replace(tzinfo=None)
    utc = datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=None)
    return utc + _cet_offset(utc)


# ---- folding: accents and case off, one character for one, so offsets carry over ----------------

@lru_cache(maxsize=4096)
def _fold_char(c: str) -> str:
    if c in "   ":
        return " "
    base = "".join(x for x in unicodedata.normalize("NFKD", c) if not unicodedata.combining(x))
    low = base.lower()
    if len(low) == 1:
        return low
    low = c.lower()
    return low if len(low) == 1 else c


def fold(text: str) -> str:
    return "".join(_fold_char(c) for c in str(text or ""))


def fold_pattern(pattern: str) -> str:
    """A regex folded like the text it runs on; escapes (\\S, \\D, ...) kept as written."""
    out, i = [], 0
    while i < len(pattern):
        named = re.match(r"\(\?P(?:<\w+>|=\w+\))", pattern[i:])
        if named:
            out.append(named.group(0))
            i += len(named.group(0))
            continue
        if pattern[i] == "\\" and i + 1 < len(pattern):
            out.append(pattern[i:i + 2])
            i += 2
            continue
        out.append(_fold_char(pattern[i]))
        i += 1
    return "".join(out)


@lru_cache(maxsize=2048)
def _rx(pattern: str, folded: bool = True, flags: int = re.I | re.M) -> re.Pattern:
    return re.compile(fold_pattern(pattern) if folded else pattern, flags)


def prepare(text: str) -> str:
    text = unicodedata.normalize("NFC", str(text or "")).replace("\r\n", "\n").replace("\r", "\n")
    return re.sub("[   ]", " ", re.sub("[​-‏⁠﻿\xad]", "", text))


# ---- loading, merging, schema -------------------------------------------------------------------

class SchemaError(ValueError):
    pass


def _strs(value, where: str, most: int = MAX_LIST) -> list[str]:
    if not isinstance(value, list) or len(value) > most or not all(isinstance(v, str) and v.strip() for v in value):
        raise SchemaError(f"{where} must be a list of up to {most} non-empty strings")
    return value


def _regexes(value, where: str, folded: bool = True) -> list[str]:
    for p in _strs(value, where):
        if len(p) > MAX_PATTERN:
            raise SchemaError(f"{where}: a pattern is too long")
        try:
            re.compile(fold_pattern(p) if folded else p)
        except re.error as error:
            raise SchemaError(f"{where}: bad pattern {p!r} ({error})")
    return value


def _check_constraint(c, where: str, field: str, formats: dict) -> None:
    if not isinstance(c, dict):
        raise SchemaError(f"{where}.constraint must be an object")
    allowed = {"type", "min", "max", "charset", "currency", "paid", "zero_is_none", "formats", "date_only",
               "max_days_ahead", "max_days_before", "pattern"}
    extra = set(c) - allowed
    if extra:
        raise SchemaError(f"{where}.constraint: unknown key(s) {sorted(extra)}")
    if c.get("type") not in CONSTRAINTS:
        raise SchemaError(f"{where}.constraint.type must be one of {CONSTRAINTS}")
    if field in CODE_FIELDS and c["type"] != "code":
        raise SchemaError(f"{where}: a code field needs a code constraint")
    for k in ("min", "max", "max_days_ahead", "max_days_before"):
        if k in c and (not isinstance(c[k], int) or isinstance(c[k], bool) or not 0 <= c[k] <= 400):
            raise SchemaError(f"{where}.constraint.{k} must be a small whole number")
    if c["type"] == "code" and (c.get("min", 4) < 3 or c.get("max", 12) > 16):
        raise SchemaError(f"{where}: a code is 3 to 16 characters")
    if c.get("charset", "digits") not in ("digits", "alnum"):
        raise SchemaError(f"{where}.constraint.charset must be digits or alnum")
    if "paid" in c:
        _regexes(c["paid"], f"{where}.constraint.paid")
    if "pattern" in c:
        _regexes([c["pattern"]], f"{where}.constraint.pattern", folded=False)
    if "formats" in c:
        for f in _strs(c["formats"], f"{where}.constraint.formats"):
            pattern = formats.get(f, f)
            _regexes([pattern], f"{where}.constraint.formats", folded=False)
            if f not in formats and not {"m", "d"} <= set(re.compile(pattern).groupindex):
                raise SchemaError(f"{where}: a date format needs named groups m and d")


def _check_spec(spec, where: str, field: str, formats: dict, depth: int = 0) -> None:
    if not isinstance(spec, dict):
        raise SchemaError(f"{where} must be an object")
    allowed = {"strategy", "labels", "gap", "exact", "skip", "pattern", "options", "constraint", "clean", "drop",
               "sentences", "multiline", "all", "join", "exclude", "max"}
    extra = set(spec) - allowed
    if extra:
        raise SchemaError(f"{where}: unknown key(s) {sorted(extra)} (descriptors hold no values, only how to read them)")
    strategy = spec.get("strategy")
    if strategy not in STRATEGIES:
        raise SchemaError(f"{where}.strategy must be one of {STRATEGIES}")
    if strategy == "first_of":
        if depth > 1 or not isinstance(spec.get("options"), list) or not 1 <= len(spec["options"]) <= 8:
            raise SchemaError(f"{where}.options must be a list of 1-8 strategies")
        for i, option in enumerate(spec["options"]):
            _check_spec(option, f"{where}.options[{i}]", field, formats, depth + 1)
    elif strategy == "regex":
        if not isinstance(spec.get("pattern"), str):
            raise SchemaError(f"{where}.pattern is needed")
        _regexes([spec["pattern"]], f"{where}.pattern", folded=False)
        groups = set(re.compile(spec["pattern"]).groupindex)
        if not ("value" in groups or (field == "coords" and {"lat", "lon"} <= groups)):
            raise SchemaError(f"{where}.pattern needs a named group 'value'")
    else:
        _strs(spec.get("labels"), f"{where}.labels")
    for k in ("gap", "skip", "sentences", "max"):
        if k in spec and (not isinstance(spec[k], int) or isinstance(spec[k], bool) or not 0 <= spec[k] <= 300):
            raise SchemaError(f"{where}.{k} must be a small whole number")
    for k in ("exact", "multiline", "all"):
        if k in spec and not isinstance(spec[k], bool):
            raise SchemaError(f"{where}.{k} must be true or false")
    if "join" in spec and (not isinstance(spec["join"], str) or len(spec["join"]) > 5):
        raise SchemaError(f"{where}.join must be a short string")
    if "clean" in spec:
        for c in _strs(spec["clean"], f"{where}.clean"):
            if c not in CLEANERS:
                raise SchemaError(f"{where}.clean: unknown step {c!r} (known: {CLEANERS})")
    for k in ("drop", "exclude"):
        if k in spec:
            _regexes(spec[k], f"{where}.{k}", folded=False)
    if "constraint" in spec:
        _check_constraint(spec["constraint"], where, field, formats)
    if field in CODE_FIELDS and strategy != "first_of" and "constraint" not in spec and depth == 0:
        raise SchemaError(f"{where}: a code field needs a code constraint")


def validate_descriptor(d, formats: dict | None = None) -> dict:
    """Raises SchemaError if `d` isn't a valid descriptor; returns it."""
    formats = formats or {}
    if not isinstance(d, dict):
        raise SchemaError("a descriptor must be an object")
    allowed = {"id", "courier", "mail_type", "match", "kinds", "required", "fields", "drift_words",
               "never_code_labels", "display", "defaults", "disabled", "about"}
    extra = set(d) - allowed
    if extra:
        raise SchemaError(f"unknown key(s) {sorted(extra)}")
    if not isinstance(d.get("id"), str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,40}", d["id"]):
        raise SchemaError("id must be short lowercase letters, digits and dashes")
    where = d["id"]
    if d.get("disabled") is True:
        return d
    if not isinstance(d.get("courier"), str) or not 1 <= len(d["courier"]) <= 30:
        raise SchemaError(f"{where}: courier must be a short name")
    match = d.get("match")
    if not isinstance(match, dict) or set(match) - {"senders", "subjects", "body"}:
        raise SchemaError(f"{where}.match must have senders, subjects and/or body")
    _strs(match.get("senders") or ["x"], f"{where}.match.senders")
    for k in ("subjects", "body"):
        if k in match:
            _regexes(match[k], f"{where}.match.{k}")
    if not match.get("senders") and not (match.get("subjects") and match.get("body")):
        raise SchemaError(f"{where}.match: without senders, both subjects and body are needed")
    kinds = d.get("kinds")
    if not isinstance(kinds, list) or not 1 <= len(kinds) <= 12:
        raise SchemaError(f"{where}.kinds must be a list of rules")
    for i, rule in enumerate(kinds):
        if not isinstance(rule, dict) or set(rule) - {"kind", "any", "none"} or rule.get("kind") not in KINDS:
            raise SchemaError(f"{where}.kinds[{i}] needs a kind in {KINDS} and markers")
        _regexes(rule.get("any"), f"{where}.kinds[{i}].any")
        if "none" in rule:
            _regexes(rule["none"], f"{where}.kinds[{i}].none")
    required = d.get("required", {})
    if not isinstance(required, dict) or any(k not in KINDS or not isinstance(v, list) or any(f not in FIELDS for f in v)
                                             for k, v in required.items()):
        raise SchemaError(f"{where}.required maps kinds to field names")
    fields = d.get("fields")
    if not isinstance(fields, dict):
        raise SchemaError(f"{where}.fields must be an object")
    for name, spec in fields.items():
        if name not in FIELDS:
            raise SchemaError(f"{where}.fields: unknown field {name!r}")
        _check_spec(spec, f"{where}.fields.{name}", name, formats)
        if name in CODE_FIELDS and not constraint_of(spec):
            raise SchemaError(f"{where}.fields.{name}: a code field needs a code constraint")
    for k in ("drift_words", "never_code_labels"):
        if k in d:
            _regexes(d[k], f"{where}.{k}")
    for i, rule in enumerate(d.get("display") or []):
        if not isinstance(rule, dict) or set(rule) - {"name", "any"} or not isinstance(rule.get("name"), str):
            raise SchemaError(f"{where}.display[{i}] needs a name and markers")
        _regexes(rule.get("any"), f"{where}.display[{i}].any")
    defaults = d.get("defaults") or {}
    if not isinstance(defaults, dict) or set(defaults) - {"sender", "item"} or not all(
            isinstance(v, str) and len(v) <= 60 for v in defaults.values()):
        raise SchemaError(f"{where}.defaults may only name a sender or item (never a code)")
    return d


def constraint_of(spec: dict) -> dict | None:
    if not isinstance(spec, dict):
        return None
    if spec.get("constraint"):
        return spec["constraint"]
    for option in spec.get("options") or []:
        found = constraint_of(option)
        if found:
            return found
    return None


@lru_cache(maxsize=1)
def _shipped_cached(mtime: float) -> dict:
    data = json.loads(SHIPPED_FILE.read_text())
    formats = (data.get("common") or {}).get("date_formats") or {}
    for d in data["descriptors"]:
        validate_descriptor(d, formats)
    return data


def shipped() -> dict:
    """The shipped layouts (a copy)."""
    return copy.deepcopy(_shipped_cached(SHIPPED_FILE.stat().st_mtime))


_OVERRIDE_CACHE: dict = {}


def override_path(home: Path) -> Path:
    return Path(home) / "redde-push" / OVERRIDE_FILE


def merge(base: dict, override: dict | None) -> tuple[dict, list[str]]:
    """`base` with `override`'s descriptors on top, by id. Problems in words."""
    merged = copy.deepcopy(base)
    problems: list[str] = []
    if not override:
        return merged, problems
    if not isinstance(override, dict) or not isinstance(override.get("descriptors"), list):
        return merged, ["your layout override was ignored: it needs a \"descriptors\" list"]
    common = override.get("common")
    formats = dict((merged.get("common") or {}).get("date_formats") or {})
    if isinstance(common, dict) and isinstance(common.get("date_formats"), dict):
        try:
            for name, pattern in common["date_formats"].items():
                _regexes([pattern], f"common.date_formats.{name}", folded=False)
            formats.update(common["date_formats"])
            merged.setdefault("common", {})["date_formats"] = formats
        except SchemaError as error:
            problems.append(f"your date formats were ignored: {error}")
    by_id = {d["id"]: i for i, d in enumerate(merged["descriptors"])}
    for d in override["descriptors"]:
        try:
            validate_descriptor(d, formats)
        except SchemaError as error:
            ident = d.get("id") if isinstance(d, dict) else "?"
            problems.append(f"descriptor {ident} in your override was ignored ({error}); the shipped one is used")
            continue
        if d["id"] in by_id:
            merged["descriptors"][by_id[d["id"]]] = copy.deepcopy(d)
        else:
            by_id[d["id"]] = len(merged["descriptors"])
            merged["descriptors"].append(copy.deepcopy(d))
    return merged, problems


def load(home: Path | None = None) -> tuple[dict, list[str]]:
    """The layouts in force for `home` (shipped + override, re-read when the file changes), and
    any problems with the override in plain words."""
    base = shipped()
    if home is None:
        return base, []
    path = override_path(home)
    try:
        stat = path.stat()
    except OSError:
        return base, []
    key = str(path)
    cached = _OVERRIDE_CACHE.get(key)
    if cached and cached[0] == (stat.st_mtime_ns, stat.st_size) and cached[1] == SHIPPED_FILE.stat().st_mtime:
        return copy.deepcopy(cached[2]), list(cached[3])
    try:
        raw = json.loads(path.read_text())
        merged, problems = merge(base, raw)
    except Exception as error:
        merged, problems = base, [f"your layout override was ignored: it isn't valid JSON ({error})"]
    _OVERRIDE_CACHE[key] = ((stat.st_mtime_ns, stat.st_size), SHIPPED_FILE.stat().st_mtime, merged, problems)
    return copy.deepcopy(merged), list(problems)


# ---- forwarded mails ----------------------------------------------------------------------------

_FWD_MARK = re.compile(
    r"^[ >]*(?:-{2,}\s*(?:forwarded message|original message|eredeti (?:üzenet|levél)|továbbított (?:üzenet|levél))"
    r"\s*-{2,}|begin forwarded message:|továbbított üzenet kezdete:)[ \t]*$", re.I | re.M)
_FWD_HEADER = re.compile(r"^[ >*]*(from|feladó|date|dátum|sent|elküldve|subject|tárgy|to|címzett|cc|másolat)\s*:\s*(.*?)[ *]*$", re.I)
_FWD_PREFIX = re.compile(r"^(?:\s*(?:re|fwd?|fw|tov[áa]bb[íi]t[áa]s|vá)\s*:\s*)+", re.I)


def unwrap(message: dict, text: str) -> tuple[dict, str]:
    """A forwarded mail as the courier sent it: sender and subject from the forwarded header block,
    the body after it. The outer mail's id and date are kept."""
    msg = dict(message)
    for _ in range(3):
        mark = _FWD_MARK.search(text)
        if not mark:
            break
        lines = text[mark.end():].lstrip("\n").split("\n")
        headers, used = {}, 0
        for line in lines:
            m = _FWD_HEADER.match(line)
            if not m:
                if not line.strip() and headers:
                    used += 1
                break
            name = fold(m.group(1))
            key = {"feladó": "from", "felado": "from", "tárgy": "subject", "targy": "subject"}.get(name, name)
            headers[key] = m.group(2)
            used += 1
        if "from" not in headers:
            break
        name, address = parseaddr(headers["from"].replace("*", ""))
        msg["from"] = name or address
        msg["address"] = address.lower()
        if headers.get("subject"):
            msg["subject"] = headers["subject"]
        msg["forwarded"] = True
        text = "\n".join(lines[used:])
    return msg, text


def sender_address(message: dict) -> str:
    address = str(message.get("address") or "").strip().lower()
    if not address:
        address = parseaddr(str(message.get("from") or ""))[1].lower()
    return address


def _sender_ok(address: str, senders: list[str]) -> bool:
    if not address:
        return False
    domain = address.rsplit("@", 1)[-1]
    for s in senders:
        s = s.lower().lstrip("@")
        if address == s or domain == s or domain.endswith("." + s):
            return True
    return False


# ---- reading one mail ---------------------------------------------------------------------------

class _Mail:
    def __init__(self, text: str):
        self.text = text
        self.folded = fold(text)
        self.lines: list[tuple[int, int]] = []
        pos = 0
        for line in text.split("\n"):
            self.lines.append((pos, pos + len(line)))
            pos += len(line) + 1
        self.blocks: dict | None = None

    def line_at(self, offset: int) -> int:
        for i, (a, b) in enumerate(self.lines):
            if a <= offset <= b:
                return i
        return len(self.lines) - 1

    def line(self, i: int) -> str:
        a, b = self.lines[i]
        return self.text[a:b]

    def fline(self, i: int) -> str:
        a, b = self.lines[i]
        return self.folded[a:b]


_LABELISH = re.compile(r"^[\W_]*[^\W\d_][^\W\d_ ]*(?: [^\W\d_]+){0,5}\s*:(?:\s|$)")


def _bare(folded_line: str) -> str:
    return re.sub(r"\s+", " ", folded_line.replace("*", "").replace("_", " ").strip().rstrip(":").strip())


def _label_pattern(label: str, gap: int, exact: bool) -> re.Pattern:
    words = [re.escape(w) for w in fold(label).split()]
    body = r"\s+".join(words)
    suffix = "" if exact else r"\w{0,4}"
    between = r"[^:\n]{0,%d}?" % gap if gap else ""
    return re.compile(r"(?<![^\W_])" + body + suffix + between + r"[ \t*_]*:[ \t]*", re.M)


def _same_line(mail: _Mail, spec: dict) -> list[str]:
    found = []
    for label in spec["labels"]:
        for m in _label_pattern(label, int(spec.get("gap") or 0), bool(spec.get("exact"))).finditer(mail.folded):
            i = mail.line_at(m.start())
            value = mail.text[m.end(): mail.lines[i][1]]
            if spec.get("multiline"):
                for j in range(i + 1, min(i + 4, len(mail.lines))):
                    nxt = mail.line(j)
                    if not nxt.strip() or _LABELISH.match(mail.fline(j)):
                        break
                    value += " " + nxt
            found.append(value)
            if not spec.get("all"):
                return found
    return found


def _next_nonblank(mail: _Mail, spec: dict) -> list[str]:
    wanted = {_bare(fold(label)) for label in spec["labels"]}
    found = []
    for i in range(len(mail.lines)):
        if _bare(mail.fline(i)) not in wanted:
            continue
        skip = int(spec.get("skip") or 0)
        for j in range(i + 1, min(i + 12, len(mail.lines))):
            if mail.line(j).strip():
                if skip:
                    skip -= 1
                    continue
                found.append(mail.line(j))
                break
        if found and not spec.get("all"):
            break
    return found


def _block_specs(descriptor: dict) -> list[dict]:
    out = []

    def walk(spec):
        if spec.get("strategy") == "label_block":
            out.append(spec)
        for option in spec.get("options") or []:
            walk(option)
    for spec in (descriptor.get("fields") or {}).values():
        walk(spec)
    return out


def _label_block(mail: _Mail, spec: dict, descriptor: dict) -> list[str]:
    if mail.blocks is None or mail.blocks[0] is not descriptor:
        known = {}
        for s in _block_specs(descriptor):
            for label in s["labels"]:
                known.setdefault(_bare(fold(label)), True)
        nonblank = [i for i in range(len(mail.lines)) if mail.line(i).strip()]
        values: dict[str, str] = {}
        k = 0
        while k < len(nonblank):
            if _bare(mail.fline(nonblank[k])) not in known:
                k += 1
                continue
            run = []
            while k < len(nonblank) and _bare(mail.fline(nonblank[k])) in known:
                run.append(nonblank[k])
                k += 1
            following = nonblank[k:k + len(run)]
            if len(following) == len(run):
                for label_line, value_line in zip(run, following):
                    values.setdefault(_bare(mail.fline(label_line)), mail.line(value_line))
                k += len(run)
        mail.blocks = (descriptor, values)
    values = mail.blocks[1]
    for label in spec["labels"]:
        if _bare(fold(label)) in values:
            return [values[_bare(fold(label))]]
    return []


def _regex(mail: _Mail, spec: dict, field: str) -> list:
    pattern = re.compile(spec["pattern"], re.I | re.M)
    found = []
    for m in pattern.finditer(mail.text):
        if field == "coords" and "lat" in m.groupdict():
            found.append((m.group("lat"), m.group("lon")))
        elif m.groupdict().get("value"):
            found.append(m.group("value"))
        if found and not spec.get("all"):
            break
    return found


# ---- cleaning and constraints -------------------------------------------------------------------

_LINKS = re.compile(r"<(?:https?|mailto):[^>\s]*>?|\[([^\]]*)\]\((?:https?|mailto):[^)]*\)", re.I)
_ABBREVIATIONS = {"kft", "zrt", "nyrt", "bt", "kkt", "ltd", "inc", "co", "gmbh", "sro", "s.r.o", "u", "krt", "stb", "dr"}


def clean(value: str, spec: dict) -> str:
    value = _LINKS.sub(lambda m: m.group(1) or "", str(value or ""))
    value = value.replace("*", "").replace("`", "")
    for pattern in spec.get("drop") or []:
        value = re.sub(pattern, "", value, flags=re.I)
    value = " ".join(value.split())
    value = value.strip(" \t,;:|>-–").strip()
    if spec.get("sentences"):
        parts = re.split(r"(?<=[.!?])\s+(?=[A-ZÁÉÍÓÖŐÚÜŰ])", value)
        value = " ".join(parts[: int(spec["sentences"])])
    steps = spec.get("clean") or []
    if "period" in steps and value.endswith("."):
        last = re.split(r"[\s(]", value[:-1])[-1].lower()
        if not (value[-2:-1].isdigit() or last in _ABBREVIATIONS):
            value = value[:-1].rstrip()
    if "hu_address" in steps:
        m = re.match(r"^(\d{4})\s*,?\s+([^,]+?)\s*,\s*(.+)$", value)
        if m:
            town = m.group(2)
            if town.isupper() and len(town) > 1:
                town = town.title()
            value = f"{m.group(1)} {town}, {m.group(3)}"
    if "capitalize" in steps and value[:1].islower():
        value = value[:1].upper() + value[1:]
    if spec.get("max"):
        value = value[: int(spec["max"])].rstrip()
    return value


def _date_from(value: str, c: dict, formats: dict, ref_ts: float, end_of_day: bool = True):
    ref = local_dt(ref_ts)
    for name in c.get("formats") or list(formats):
        pattern = formats.get(name, name)
        m = re.search(pattern, value, re.I)
        if not m:
            continue
        g = m.groupdict()
        try:
            month, day = int(g["m"]), int(g["d"])
            year = int(g["y"]) if g.get("y") else ref.year
            hour = int(g["H"]) if g.get("H") else (23 if end_of_day else 0)
            minute = int(g["M"]) if g.get("M") else (59 if end_of_day else 0)
            dt = datetime(year, month, day, hour, minute)
        except (KeyError, TypeError, ValueError):
            continue
        if not g.get("y") and dt < ref - timedelta(days=1):
            try:
                dt = dt.replace(year=dt.year + 1)
            except ValueError:
                continue
        lo = ref - timedelta(days=int(c.get("max_days_before", 1)))
        hi = ref + timedelta(days=int(c.get("max_days_ahead", 60)))
        if not lo <= dt <= hi:
            continue
        return dt, bool(g.get("H"))
    return None


def constrain(field: str, value, c: dict | None, formats: dict, ref_ts: float):
    """The value as a field holds it, or None when it doesn't fit. Codes: (code, as written)."""
    c = c or {}
    kind = c.get("type") or ("code" if field in CODE_FIELDS else "text")
    if kind == "coords":
        try:
            lat, lon = float(value[0]), float(value[1])
        except (TypeError, ValueError, IndexError):
            return None
        return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else None
    value = str(value or "").strip()
    if not value:
        return None
    if kind == "code":
        lo, hi = int(c.get("min", 4)), int(c.get("max", 12))
        tokens = re.match(r"^([A-Za-z0-9]+)(?:([ -])([A-Za-z0-9]+))?(?=$|[\s.,;:)!])", value)
        if not tokens:
            return None
        candidates = []
        if tokens.group(3):
            candidates.append(tokens.group(0))
        candidates.append(tokens.group(1))
        for shown in candidates:
            if re.match(r"[ -]\d", value[len(shown):]):
                continue   # part of a longer spaced group ("55 12 90"): never a partial code
            code = re.sub(r"[ -]", "", shown)
            ok = code.isdigit() if c.get("charset", "digits") == "digits" else (code.isascii() and code.isalnum())
            if ok and lo <= len(code) <= hi and any(ch.isdigit() for ch in code):
                return code, shown
        return None
    if kind == "money":
        folded = fold(value)
        for pattern in c.get("paid") or []:
            if _rx(pattern).search(folded):
                return {"paid": True}
        m = re.search(r"(\d{1,3}(?:[ .]\d{3})+|\d+)(?:[.,](\d{1,2}))?\s*(Ft|HUF|EUR|€|forint)?", value, re.I)
        if not m:
            return None
        amount = m.group(1)
        if int(re.sub(r"\D", "", amount) or 0) == 0 and not int(m.group(2) or 0):
            return {"zero": True}
        currency = m.group(3) or c.get("currency") or "Ft"
        currency = {"ft": "Ft", "forint": "Ft", "huf": "HUF", "eur": "EUR"}.get(currency.lower(), currency)
        return {"amount": f"{amount} {currency}"}
    if kind == "date":
        got = _date_from(value, c, formats, ref_ts, end_of_day=not c.get("date_only"))
        return got
    if kind == "id":
        m = re.match(r"^[A-Za-z0-9][A-Za-z0-9-]*", value)
        if not m:
            return None
        ident = m.group(0)
        lo, hi = int(c.get("min", 5)), int(c.get("max", 32))
        return ident if lo <= len(ident) <= hi and any(ch.isdigit() for ch in ident) else None
    # text
    if c.get("pattern") and not re.search(c["pattern"], value, re.I):
        return None
    if len(value) < int(c.get("min", 2)):
        return None
    return value[: int(c.get("max", 120))]


def _read(mail: _Mail, descriptor: dict, field: str, spec: dict, formats: dict, ref_ts: float,
          inherited: dict | None = None) -> list:
    """Every value the field's strategy finds that fits its constraint, cleaned."""
    merged = dict(inherited or {})
    merged.update({k: v for k, v in spec.items() if k != "options"})
    strategy = spec["strategy"]
    if strategy == "first_of":
        for option in spec["options"]:
            base = {k: v for k, v in merged.items() if k not in ("strategy", "labels", "pattern")}
            got = _read(mail, descriptor, field, option, formats, ref_ts, base)
            if got:
                return got
        return []
    if strategy == "same_line":
        raw = _same_line(mail, merged)
    elif strategy == "next_nonblank":
        raw = _next_nonblank(mail, merged)
    elif strategy == "label_block":
        raw = _label_block(mail, merged, descriptor)
    else:
        raw = _regex(mail, merged, field)
    out = []
    for value in raw:
        if field != "coords":
            value = clean(value, merged)
            if any(re.search(p, value, re.I) for p in merged.get("exclude") or []):
                continue
        fitted = constrain(field, value, merged.get("constraint"), formats, ref_ts)
        if fitted is not None:
            out.append(fitted)
            if not merged.get("all"):
                break
    return out


def _matches(rule_any, folded: str) -> bool:
    return any(_rx(p).search(folded) for p in rule_any or [])


def select(layouts: dict, message: dict, text: str) -> tuple[dict | None, list[dict]]:
    """The best-matching descriptor, and every descriptor whose sender matched (for drift)."""
    address = sender_address(message)
    fsubject = fold(_FWD_PREFIX.sub("", str(message.get("subject") or "")))
    ftext = fold(text)
    best, best_score, by_sender = None, -1, []
    for d in layouts.get("descriptors") or []:
        if d.get("disabled"):
            continue
        m = d.get("match") or {}
        senders = m.get("senders") or []
        if senders:
            if not _sender_ok(address, senders):
                continue
            by_sender.append(d)
        score = 1 if senders else 0
        if m.get("subjects"):
            if not _matches(m["subjects"], fsubject):
                continue
            score += 2
        if m.get("body"):
            if not _matches(m["body"], ftext):
                continue
            score += 2
        if score > best_score:
            best, best_score = d, score
    return best, by_sender


_LABEL_SEQ = re.compile(r"^[\W_]*([^\W\d_]+(?: [^\W\d_]+){0,4})\s*:", re.M)


def fingerprint(message: dict, text: str) -> str:
    """The mail's layout: sender, subject with numbers blanked, the sequence of its labels."""
    address = sender_address(message)
    domain = address.rsplit("@", 1)[-1]
    subject = re.sub(r"\d+", "#", fold(_FWD_PREFIX.sub("", str(message.get("subject") or ""))))
    subject = " ".join(subject.split())
    labels = [m.group(1) for m in _LABEL_SEQ.finditer(fold(text).replace("*", ""))][:30]
    basis = f"{domain}|{subject}|{'|'.join(labels)}"
    return hashlib.sha1(basis.encode()).hexdigest()[:16]


def _empty(courier: str) -> dict:
    return {"courier": courier, "display": courier, "zbox": False, "sender": None, "item": None, "locker": None,
            "address": None, "note": None, "lat": None, "lon": None, "code": None, "code_display": None,
            "auth_code": None, "cod": None, "cod_paid": False, "cod_zero": False, "deadline": None,
            "deadline_ts": None, "deadline_label": None, "deadline_timed": False, "planned": None,
            "parcel_id": None, "ids": []}


def deadline_label(dt: datetime) -> str:
    return dt.strftime("%a %b %d %H:%M").replace(" 0", " ")


def read(layouts: dict, message: dict, text: str, now: float | None = None) -> dict | None:
    """One mail read through the layouts: the fields, its kind (`status`), and — when it clearly
    comes from a known courier about a parcel but can't be read — status "unreadable". None when
    the mail isn't a known courier's parcel mail."""
    import time
    text = prepare(text)
    msg, body = unwrap(message, text)
    when = message.get("date")
    try:
        when = float(when)
    except (TypeError, ValueError):
        when = float(now if now is not None else time.time())
    descriptor, by_sender = select(layouts, msg, body)
    if descriptor is None and not by_sender:
        return None
    common = layouts.get("common") or {}
    formats = common.get("date_formats") or {}
    subject = _FWD_PREFIX.sub("", str(msg.get("subject") or "")).strip()
    folded_all = fold(f"{subject}\n{body}")
    base = {"mail_id": str(message.get("id") or ""), "subject": subject[:160], "date": when,
            "fingerprint": fingerprint(msg, body), "forwarded": bool(msg.get("forwarded"))}

    def drift(d: dict | None, kind: str | None, missing: list[str], parsed: dict | None = None) -> dict | None:
        words = (d or {}).get("drift_words") or common.get("drift_words") or []
        hits = {p for p in words if _rx(p).search(folded_all)}
        if kind is None and (len(hits) < 2 or message.get("bulk")):
            return None   # a newsletter or an unrelated mail from the courier: not drift
        out = dict(parsed or _empty((d or by_sender[0])["courier"]))
        out.update(base)
        out.update({"status": "unreadable", "kind": kind, "missing": missing,
                    "descriptor": (d or by_sender[0])["id"]})
        return out

    if descriptor is None:
        return drift(by_sender[0], None, [])
    kind = None
    for rule in descriptor["kinds"]:
        if _matches(rule["any"], folded_all) and not _matches(rule.get("none"), folded_all):
            kind = rule["kind"]
            break
    if kind is None:
        return drift(descriptor, None, [])

    mail = _Mail(body)
    out = _empty(descriptor["courier"])
    out.update(base)
    for rule in descriptor.get("display") or []:
        if _matches(rule["any"], folded_all):
            out["display"] = rule["name"]
            out["zbox"] = "z-box" in fold(rule["name"])
            break
    fields = dict((common.get("fields") or {}))
    fields.update(descriptor.get("fields") or {})
    got = {name: _read(mail, descriptor, name, spec, formats, when) for name, spec in fields.items()}
    for name in ("sender", "item", "locker", "address", "note"):
        values = [v for v in got.get(name) or [] if isinstance(v, str)]
        if values:
            joiner = (fields[name].get("join") or ", ") if fields[name].get("all") else None
            out[name] = joiner.join(dict.fromkeys(values)) if joiner else values[0]
    for name, value in (descriptor.get("defaults") or {}).items():
        out[name] = out.get(name) or value
    ids = []
    if got.get("parcel_id"):
        out["parcel_id"] = got["parcel_id"][0]
        ids.append(out["parcel_id"])
    ids += [v for v in got.get("other_ids") or [] if isinstance(v, str)]
    out["ids"] = list(dict.fromkeys(ids))
    if got.get("coords"):
        out["lat"], out["lon"] = got["coords"][0]
    money = (got.get("cod") or [None])[0]
    if isinstance(money, dict):
        out["cod"] = money.get("amount")
        out["cod_paid"] = bool(money.get("paid"))
        out["cod_zero"] = bool(money.get("zero"))
    for name in ("deadline", "planned"):
        found = (got.get(name) or [None])[0]
        if not found:
            continue
        dt, timed = found
        if name == "planned":
            out["planned"] = dt.date().isoformat()
        else:
            out["deadline"] = dt.isoformat(timespec="minutes")
            out["deadline_ts"] = local_ts(dt)
            out["deadline_label"] = deadline_label(dt)
            out["deadline_timed"] = timed

    # Codes: verbatim in the mail, never an id of the same mail, never on a doorstep-PIN line.
    never = (descriptor.get("never_code_labels") or []) + (common.get("never_code_labels") or [])
    id_norm = {re.sub(r"[\s-]", "", i).upper() for i in out["ids"]}
    for name in CODE_FIELDS:
        found = (got.get(name) or [None])[0]
        if not found:
            continue
        code, shown = found
        if shown not in body or code.upper() in id_norm:
            continue
        line_folded = ""
        at = body.find(shown)
        while at >= 0:
            line_folded = mail.fline(mail.line_at(at))
            if not any(_rx(p).search(line_folded) for p in never):
                break
            at = body.find(shown, at + 1)
        if at < 0:
            continue
        if name == "code":
            out["code"], out["code_display"] = code, shown
        else:
            out["auth_code"] = shown
    if out["code"] and out["auth_code"] and re.sub(r"[\s-]", "", out["auth_code"]) == out["code"]:
        out["code"] = out["code_display"] = None
    out["descriptor"] = descriptor["id"]
    out["kind"] = kind
    out["status"] = kind
    out["tracking"] = out["parcel_id"]
    missing = [f for f in (descriptor.get("required") or {}).get(kind, []) if not _has(out, f)]
    out["missing"] = missing
    if missing:
        return drift(descriptor, kind, missing, out)
    return out


def _has(parsed: dict, field: str) -> bool:
    if field == "coords":
        return parsed.get("lat") is not None
    if field == "cod":
        return bool(parsed.get("cod") or parsed.get("cod_paid") or parsed.get("cod_zero"))
    return bool(parsed.get(field))


# ---- fixtures ------------------------------------------------------------------------------------

def _fixture_ts(value) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()


def fixtures(home: Path | None = None) -> list[dict]:
    """Shipped fixtures, then the home's own (added by self-repair or by hand)."""
    out = []
    sources = [(SHIPPED_FIXTURES, "shipped")]
    if home is not None:
        sources.append((Path(home) / "redde-push" / USER_FIXTURES, "yours"))
    for path, origin in sources:
        try:
            data = json.loads(path.read_text())
        except Exception:
            continue
        for f in data.get("fixtures") or []:
            if isinstance(f, dict) and isinstance(f.get("expect"), dict):
                out.append({**f, "origin": origin})
    return out


def fixture_input(f: dict) -> tuple[dict, str]:
    msg = dict(f.get("message") or {})
    msg["date"] = _fixture_ts(msg.get("date") or 0)
    text = "\n".join(f["lines"]) if isinstance(f.get("lines"), list) else str(f.get("text") or "")
    return msg, text


def check_fixture(layouts: dict, f: dict) -> tuple[bool, list[str]]:
    msg, text = fixture_input(f)
    got = read(layouts, msg, text, now=msg["date"]) or {}
    lines, ok = [], True
    for key, want in f["expect"].items():
        if key == "note_contains":
            have = got.get("note") or ""
            good = str(want) in have
        elif key == "deadline":
            have = (got.get("deadline") or "").replace("T", " ") or None
            good = have == want
        else:
            have = got.get(key)
            good = have == want
        ok = ok and good
        lines.append(f"  {key}: {'ok' if good else 'FAIL'}" + ("" if good else f" (want {want!r}, got {have!r})"))
    return ok, lines


def selftest(home: Path | None = None, layouts: dict | None = None) -> dict:
    """Every fixture read through the layouts: {total, passed, failed: [names], lines}."""
    if layouts is None:
        layouts = load(home)[0]
    failed, lines, cases = [], [], fixtures(home)
    for f in cases:
        try:
            ok, detail = check_fixture(layouts, f)
        except Exception as error:   # a fixture that breaks the engine fails, it doesn't crash the test
            ok, detail = False, [f"  error: {error}"]
        lines.append(f"{'PASS' if ok else 'FAIL'} {f.get('name')} ({f['origin']})")
        lines.extend(detail)
        if not ok:
            failed.append(str(f.get("name")))
    passed = len(cases) - len(failed)
    lines.append(f"{passed}/{len(cases)} test mails read correctly")
    return {"total": len(cases), "passed": passed, "failed": failed, "lines": lines}


def is_candidate(layouts: dict, message: dict, preview: str) -> bool:
    """Cheap check before reading a whole mail: does it come (or was it forwarded) from a courier
    some descriptor knows?"""
    msg, _ = unwrap(message, prepare(preview or ""))
    address = sender_address(msg)
    return any(_sender_ok(address, (d.get("match") or {}).get("senders") or [])
               for d in layouts.get("descriptors") or [] if not d.get("disabled"))
