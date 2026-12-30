"""The startup banner and report lines, byte for byte, in color and plain. The golden
files were taken from the shipped banner on 2026-11-24; a change to the art or colors
must update them on purpose. Written from the mutmut survivors of 2026-11-24."""
from pathlib import Path

from core import banner as B
from core.version import VERSION

GOLDEN = Path(__file__).parent / "golden"
RESET = "\033[0m"


def fg(rgb):
    return "\033[38;2;%d;%d;%dm" % rgb


def test_banner_in_color_is_unchanged():
    assert "\n".join(B.lines(True, "debug")) + "\n" == (GOLDEN / "banner_color.txt").read_text().replace("{version}", VERSION)


def test_banner_plain_is_unchanged():
    assert "\n".join(B.lines(False)) + "\n" == (GOLDEN / "banner_plain.txt").read_text().replace("{version}", VERSION)


def test_report_lines_in_color():
    label = "\033[1m" + fg((228, 238, 255)) + "P1" + RESET
    assert B.side(1, "waiting", color=True) == f"  {label}  {fg((138, 155, 184))}waiting{RESET}"
    assert B.side(1, "Pi-hole", "http://p", "ok", color=True) == (
        f"  {label}  {fg((95, 180, 255))}{'Pi-hole'.ljust(13)}{RESET} http://p   {fg((126, 224, 160))}● ok{RESET}")
    assert B.side(1, "Pi-hole", "http://p", color=True) == f"  {label}  {fg((95, 180, 255))}{'Pi-hole'.ljust(13)}{RESET} http://p"
    assert B.problem(1, "bad", True) == f"  {label}  {fg((255, 190, 92))}bad{RESET}"
    assert B.ok(1, "fine", True) == f"  {label}  {fg((126, 224, 160))}fine{RESET}"
    assert B.detail("note", True) == f"      {fg((138, 155, 184))}note{RESET}"
    assert B.side(2, "x") == "  P2  x" and B.problem(2, "x") == "  P2  x" and B.ok(2, "x") == "  P2  x"


def test_paint_edges():
    assert B._paint("", (1, 2, 3), True) == ""
    assert B._paint("a", (1, 2, 3), True) == fg((1, 2, 3)) + "a" + RESET
    assert B._paint("a", (1, 2, 3), True, bold=True) == "\033[1m" + fg((1, 2, 3)) + "a" + RESET
    assert B._paint("a", (1, 2, 3), False, bold=True) == "a"


def test_blocks_odd_rows_and_colors():
    a, b, c = (1, 1, 1), (2, 2, 2), (3, 3, 3)
    assert B._blocks(["1"], [a], False) == ["▀"]
    assert B._blocks(["10", "01", "11"], [a, b, c], True) == [
        fg(a) + "▀" + RESET + fg(b) + "▄" + RESET,
        fg(c) + "▀" + RESET + fg(c) + "▀" + RESET,
    ]
    assert B._blocks(["11", "11"], [a, b], True) == [(fg(a) + "\033[48;2;2;2;2m" + "▀" + RESET) * 2]
    assert B._blocks(["11", "11"], [a, a], True) == [(fg(a) + "█" + RESET) * 2]
    assert B._blocks(["0110", "0000"], [a, a], False) == [" ▀▀"]


def test_elapsed_ten_minute_edge():
    assert B.elapsed(570) == "9 min 30 s" and B.elapsed(630) == "10 min" and B.elapsed(659) == "10 min"
