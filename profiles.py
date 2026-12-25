"""Lighting profiles: save, load, rename, delete, and remember the last one used."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from effects import LightingState
from settings import data_dir, read_json, write_json_atomic

log = logging.getLogger("mprgb.profiles")

MAX_NAME = 40


class ProfileError(ValueError):
    pass


@dataclass
class Profile:
    name: str
    state: LightingState


@dataclass
class LastSession:
    state: LightingState
    profile: str | None = None
    device_key: str | None = None      # which device it was last applied to
    applied: bool = False              # the device accepted it (not proof the LEDs changed)


def clean_name(name: str) -> str:
    name = " ".join(str(name).split())
    if not name:
        raise ProfileError("Give the profile a name.")
    if len(name) > MAX_NAME:
        raise ProfileError(f"Profile names can be up to {MAX_NAME} characters.")
    return name


class ProfileStore:
    def __init__(self, path: Path | None = None):
        self.path = path or (data_dir() / "profiles.json")
        self._profiles: dict[str, Profile] = {}
        self.last: LastSession | None = None
        self.load()

    # -- persistence -------------------------------------------------------
    def load(self) -> None:
        raw = read_json(self.path, {})
        self._profiles = {}
        self.last = None
        if not isinstance(raw, dict):
            return
        for item in raw.get("profiles", []):
            try:
                name = clean_name(item["name"])
                self._profiles[name] = Profile(name, LightingState.from_dict(item["state"]))
            except (KeyError, TypeError, ProfileError):
                continue
        last = raw.get("last")
        if isinstance(last, dict) and isinstance(last.get("state"), dict):
            self.last = LastSession(
                state=LightingState.from_dict(last["state"]),
                profile=last.get("profile") if last.get("profile") in self._profiles else None,
                device_key=last.get("device_key"),
                applied=bool(last.get("applied")),
            )

    def _write(self) -> None:
        payload = {
            "version": 1,
            "profiles": [{"name": p.name, "state": p.state.to_dict()}
                         for p in self._profiles.values()],
            "last": None if self.last is None else {
                "state": self.last.state.to_dict(), "profile": self.last.profile,
                "device_key": self.last.device_key, "applied": self.last.applied},
        }
        try:
            write_json_atomic(self.path, payload)
        except OSError as exc:
            log.error("Could not save profiles: %s", exc)

    # -- profiles ----------------------------------------------------------
    def names(self) -> list[str]:
        return sorted(self._profiles, key=str.lower)

    def get(self, name: str) -> Profile:
        found = self._find(name)
        if found is None:
            raise ProfileError(f"There is no profile called “{name}”.")
        return self._profiles[found]

    def _find(self, name: str) -> str | None:
        lowered = name.lower()
        return next((n for n in self._profiles if n.lower() == lowered), None)

    def exists(self, name: str) -> bool:
        return self._find(name) is not None

    def save(self, name: str, state: LightingState, overwrite: bool = False) -> Profile:
        name = clean_name(name)
        existing = self._find(name)
        if existing is not None:
            if not overwrite:
                raise ProfileError(f"A profile called “{existing}” already exists.")
            del self._profiles[existing]
        profile = Profile(name, state.copy())
        self._profiles[name] = profile
        self._write()
        return profile

    def rename(self, old: str, new: str) -> None:
        new = clean_name(new)
        profile = self.get(old)
        old = profile.name
        clash = self._find(new)
        if clash is not None and clash != old:
            raise ProfileError(f"A profile called “{clash}” already exists.")
        del self._profiles[old]
        profile.name = new
        self._profiles[new] = profile
        if self.last and self.last.profile == old:
            self.last.profile = new
        self._write()

    def delete(self, name: str) -> None:
        name = self.get(name).name
        del self._profiles[name]
        if self.last and self.last.profile == name:
            self.last.profile = None
        self._write()

    # -- last session ------------------------------------------------------
    def remember(self, state: LightingState, profile: str | None,
                 device_key: str | None, applied: bool) -> None:
        self.last = LastSession(state.copy(), profile if profile in self._profiles else None,
                                device_key, applied)
        self._write()
