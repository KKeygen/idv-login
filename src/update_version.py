"""Compare release versions used by the update prompt."""

import re


_RELEASE = re.compile(r"v?(\d+)\.(\d+)(?:\.(\d+))?(?:-(beta|stable))?\Z", re.IGNORECASE)


def release_version_key(version):
    """Return a sortable key, or None for an unrecognized release version."""
    if not isinstance(version, str):
        return None
    match = _RELEASE.fullmatch(version.strip())
    if not match:
        return None
    major, minor, patch, stage = match.groups()
    return (int(major), int(minor), int(patch or 0), 0 if stage and stage.lower() == 'beta' else 1)


def is_newer_release(current, candidate):
    current_key = release_version_key(current)
    candidate_key = release_version_key(candidate)
    if current_key is None or candidate_key is None:
        return None
    return candidate_key > current_key
