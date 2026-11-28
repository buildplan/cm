"""Tag parsing, version comparison, and update strategy resolution helpers."""

import re
from typing import NamedTuple

TAG_STRATEGIES = frozenset({"semver", "major-lock", "minor-lock"})

_CLEAN_TAG_RE = re.compile(
    r"^(?P<prefix>[vV]|.*?(?:[-_]|(?<!\d)\.)[vV]?)??"
    r"(?P<version>\d+(?:\.\d+)*)"
    r"(?P<suffix>(?:[-_].*|\.(?!\d).*)?)$"
)
_FALLBACK_TAG_RE = re.compile(
    r"^(?P<prefix>[^\d]*?)(?P<version>\d+(?:\.\d+)*)(?P<suffix>.*)$"
)

_DOCKER_HUB_PREFIXES = (
    "docker.io/",
    "index.docker.io/",
    "registry-1.docker.io/",
)


class ParsedTag(NamedTuple):
    """Structured representation of a container tag's prefix, version, and suffix."""

    prefix: str
    version: tuple[int, ...]
    suffix: str


def parse_tag(tag: str) -> ParsedTag | None:
    """Parse a tag into (prefix, version_tuple, suffix), or None if no version exists."""
    m = _CLEAN_TAG_RE.match(tag) or _FALLBACK_TAG_RE.match(tag)
    if not m:
        return None
    prefix = m.group("prefix") or ""
    version = tuple(int(p) for p in m.group("version").split("."))
    suffix = m.group("suffix") or ""
    return ParsedTag(prefix=prefix, version=version, suffix=suffix)


def normalize_version(version: tuple[int, ...]) -> tuple[int, ...]:
    """Strip trailing zero segments while preserving at least one segment."""
    parts = list(version)
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def parse_version(tag: str) -> tuple[int, ...]:
    """Extract a normalized numeric version tuple from a tag, or (-1,) if unparseable."""
    parsed = parse_tag(tag)
    if parsed is None:
        return (-1,)
    return normalize_version(parsed.version)


def is_version_prefix_of(current_tag: str, candidate_tag: str) -> bool:
    """Return True when current_tag is a shorter precision prefix of candidate_tag."""
    cur = parse_tag(current_tag)
    cand = parse_tag(candidate_tag)
    if cur is None or cand is None:
        return False
    return (
        len(cur.version) < len(cand.version)
        and cand.version[: len(cur.version)] == cur.version
    )


def get_latest_tag(tags: list[str], current_tag: str, strategy: str) -> str | None:
    """Return the highest matching tag for current_tag under the given strategy."""
    if strategy not in TAG_STRATEGIES:
        return None

    cur = parse_tag(current_tag)
    if cur is None:
        return None

    prefix_pat = "v?" if cur.prefix in ("", "v") else re.escape(cur.prefix)
    suffix_pat = re.escape(cur.suffix)

    major = cur.version[0]
    if strategy == "major-lock":
        if len(cur.version) == 1:
            ver_pat = rf"{major}(?:\.\d+)*"
        else:
            ver_pat = rf"{major}\.\d+(?:\.\d+)*"
    elif strategy == "minor-lock":
        if len(cur.version) == 1:
            ver_pat = rf"{major}(?:\.\d+)*"
        elif len(cur.version) == 2:
            ver_pat = rf"{major}\.{cur.version[1]}(?:\.\d+)*"
        else:
            ver_pat = rf"{major}\.{cur.version[1]}\.\d+(?:\.\d+)*"
    else:  # semver
        if len(cur.version) == 1:
            ver_pat = r"\d+(?:\.\d+)*"
        else:
            ver_pat = r"\d+\.\d+(?:\.\d+)*"

    pattern = re.compile(rf"^({prefix_pat})({ver_pat}){suffix_pat}$")

    candidates: list[tuple[str, str, tuple[int, ...], tuple[int, ...]]] = []
    for tag in tags:
        m = pattern.match(tag)
        if not m:
            continue
        cand_prefix = m.group(1)
        raw_ver = tuple(int(p) for p in m.group(2).split("."))
        # Guard against single-segment date/build integers (e.g., 20250312-alpine) beating small majors
        if (
            strategy == "semver"
            and len(raw_ver) == 1
            and major < 1000
            and raw_ver[0] >= 10000
        ):
            continue
        candidates.append((tag, cand_prefix, raw_ver, normalize_version(raw_ver)))

    if not candidates:
        return None

    best = max(
        candidates,
        key=lambda c: (
            c[3],
            c[1] == cur.prefix,
            len(c[2]) == len(cur.version),
            len(c[2]),
            c[0],
        ),
    )
    return best[0]


def split_image_ref(image_ref: str) -> tuple[str, str]:
    """Split an image reference into (repo, tag), preserving registry ports and stripping digests."""
    ref = image_ref.split("@", 1)[0]
    last_slash = ref.rfind("/")
    last_colon = ref.rfind(":")
    if last_colon > last_slash:
        return ref[:last_colon], ref[last_colon + 1 :]
    return ref, "latest"


def parse_image_registry(image_ref: str) -> tuple[str, str, str]:
    """Return (registry, repo, tag) for an OCI image reference."""
    image_repo, tag = split_image_ref(image_ref)
    registry = "registry-1.docker.io"
    repo = image_repo
    if "/" in image_repo:
        first, rest = image_repo.split("/", 1)
        if "." in first or ":" in first or first == "localhost":
            registry = first
            repo = rest

    if registry in ("docker.io", "index.docker.io"):
        registry = "registry-1.docker.io"
    if registry == "registry-1.docker.io" and "/" not in repo:
        repo = f"library/{repo}"
    return registry, repo, tag


def resolve_update_strategy(
    update_strategies: dict[str, str], image_ref: str, container_name: str
) -> str:
    """Resolve the update strategy for a container using exact/canonical keys, defaulting to 'digest'."""
    if not update_strategies:
        return "digest"

    image_repo, _ = split_image_ref(image_ref)
    keys_to_try = [image_ref, container_name, image_repo]

    stripped_repo = image_repo
    for hub_prefix in _DOCKER_HUB_PREFIXES:
        if stripped_repo.startswith(hub_prefix):
            stripped_repo = stripped_repo[len(hub_prefix) :]
            keys_to_try.append(stripped_repo)
            break

    if stripped_repo.startswith("library/"):
        keys_to_try.append(stripped_repo[len("library/") :])

    for key in keys_to_try:
        strategy = update_strategies.get(key)
        if strategy:
            return strategy

    return "digest"
