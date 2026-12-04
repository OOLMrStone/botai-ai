"""Profiles shared by the local B2B launchers and backend controls."""
from typing import NamedTuple


class RuntimeProfile(NamedTuple):
    project: str
    runtime_relative: str
    frontend_port: int
    api_port: int
    mail_port: int


PROFILES = {
    'default': RuntimeProfile('botai-b2b-local', 'runtime/b2b-local', 13004, 18086, 18027),
    'partner-check': RuntimeProfile('botai-b2b-local-partner-check', 'runtime/b2b-local-partner-check',
                                    13014, 18096, 18037),
}
