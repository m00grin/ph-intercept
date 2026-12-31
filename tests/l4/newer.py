"""A "newer release" for the update tests: the test image plus /l5-update, so a test can tell which
image a container runs."""
import subprocess

MARK = "/l5-update"


def build(base: str, tag: str) -> str:
    dockerfile = f"FROM {base}\nUSER root\nRUN echo new > {MARK}\nUSER 1000\n"
    subprocess.run(["docker", "build", "-q", "-t", tag, "--label", "ph-intercept-test=update-image", "-"],
                   input=dockerfile, text=True, check=True, capture_output=True)
    return tag


def remove(tag: str):
    subprocess.run(["docker", "image", "rm", tag], capture_output=True)
