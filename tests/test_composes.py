"""The per-ad-blocker composes: each its own default port, and Blocky's and TelltaleDNS's in step with the main compose."""
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
BLOCKY = ROOT / "docs" / "setup" / "blocky-compose.yaml"
TELLTALE = ROOT / "docs" / "setup" / "telltale-compose.yaml"
# The defaults people already run, and Blocky's. They never change (an existing install would move).
PORTS = {"compose.yaml": "4653:4653", "adguard/compose.yaml": "4663:4653", "technitium/compose.yaml": "4673:4653",
         "docs/setup/blocky-compose.yaml": "4683:4653", "docs/setup/telltale-compose.yaml": "4693:4653"}
# Blocky's compose is the main compose with exactly these lines changed.
BLOCKY_CHANGES = [
    ('      # The address you open to manage your ad-blocker: Pi-hole v6, AdGuard Home, Technitium, Blocky, or TelltaleDNS\n      BLOCKER_URL: "http://CHANGE.ME"\n',
     '      # Blocky\'s HTTP port (not DNS port 53), like "http://192.168.1.2:4000"\n      BLOCKER_URL: "http://CHANGE.ME:4000"\n'),
    ("      # Pi-hole: an app password. AdGuard Home or Technitium: your login password. Blocky or TelltaleDNS: remove this line.\n"
     "      BLOCKER_PASSWORD: ${BLOCKER_PASSWORD}\n      # AdGuard Home and Technitium: your login username\n"
     '      # BLOCKER_USERNAME: "admin"\n      # Technitium: an API token instead of a username and password. TelltaleDNS: an API token.\n'
     "      # BLOCKER_TOKEN: ${BLOCKER_TOKEN}\n", ""),
    ('      # "false" if your ad-blocker uses HTTPS with a self-signed certificate\n',
     '      # "false" if Blocky uses HTTPS with a self-signed certificate\n'),
    ("      # Blocky only: the folder Blocky writes its CSV query log to\n      # - /path/to/blocky/logs:/blocky-logs:ro\n",
     "      # The folder Blocky writes its CSV query log to\n      - /path/to/blocky/logs:/blocky-logs:ro\n"),
    ('      # Change the left side if 4653 is taken\n      - "4653:4653"\n', '      # Change the left side if 4683 is taken\n      - "4683:4653"\n'),
]


# TelltaleDNS's compose is the main compose with exactly these lines changed.
TELLTALE_CHANGES = [
    ('      # The address you open to manage your ad-blocker: Pi-hole v6, AdGuard Home, Technitium, Blocky, or TelltaleDNS\n      BLOCKER_URL: "http://CHANGE.ME"\n',
     '      # TelltaleDNS\'s web address (not DNS port 53), like "http://192.168.1.2:8053"\n      BLOCKER_URL: "http://CHANGE.ME:8053"\n'),
    ("      # Pi-hole: an app password. AdGuard Home or Technitium: your login password. Blocky or TelltaleDNS: remove this line.\n"
     "      BLOCKER_PASSWORD: ${BLOCKER_PASSWORD}\n      # AdGuard Home and Technitium: your login username\n"
     '      # BLOCKER_USERNAME: "admin"\n      # Technitium: an API token instead of a username and password. TelltaleDNS: an API token.\n'
     "      # BLOCKER_TOKEN: ${BLOCKER_TOKEN}\n",
     "      # An API token with the write scope (TelltaleDNS: Settings, API tokens), from .env\n      BLOCKER_TOKEN: ${BLOCKER_TOKEN}\n"),
    ('      # "false" if your ad-blocker uses HTTPS with a self-signed certificate\n',
     '      # "false" if TelltaleDNS uses HTTPS with a self-signed certificate\n'),
    ("      # Blocky only: the folder Blocky writes its CSV query log to\n      # - /path/to/blocky/logs:/blocky-logs:ro\n", ""),
    ('      # Change the left side if 4653 is taken\n      - "4653:4653"\n', '      # Change the left side if 4693 is taken\n      - "4693:4653"\n'),
]

def test_each_ad_blocker_keeps_its_own_port():
    for rel, port in PORTS.items():
        assert yaml.safe_load((ROOT / rel).read_text())["services"]["ph-intercept"]["ports"] == [port], rel
    assert len(set(PORTS.values())) == len(PORTS)


def test_blocky_compose_is_the_main_compose_with_the_blocky_lines():
    text = (ROOT / "compose.yaml").read_text()
    for old, new in BLOCKY_CHANGES:
        assert text.count(old) == 1, f"compose.yaml changed: update the Blocky compose too ({old[:50]!r})"
        text = text.replace(old, new)
    assert BLOCKY.read_text() == text


def test_blocky_page_shows_the_file_as_is():
    page = (ROOT / "docs" / "setup" / "blocky.md").read_text()
    blocks = [b for b in re.findall(r"^```yaml\n(.*?)^```", page, re.S | re.M) if "ph-intercept:" in b]
    assert blocks == [BLOCKY.read_text()]
    assert "[`blocky-compose.yaml`](blocky-compose.yaml)" in page and "open port 4683" in page


def test_telltale_compose_is_the_main_compose_with_the_telltale_lines():
    text = (ROOT / "compose.yaml").read_text()
    for old, new in TELLTALE_CHANGES:
        assert text.count(old) == 1, f"compose.yaml changed: update the TelltaleDNS compose too ({old[:50]!r})"
        text = text.replace(old, new)
    assert TELLTALE.read_text() == text


def test_telltale_page_shows_the_file_as_is():
    page = (ROOT / "docs" / "setup" / "telltale.md").read_text()
    blocks = [b for b in re.findall(r"^```yaml\n(.*?)^```", page, re.S | re.M) if "ph-intercept:" in b]
    assert blocks == [TELLTALE.read_text()]
    assert "[`telltale-compose.yaml`](telltale-compose.yaml)" in page and "open port 4693" in page
