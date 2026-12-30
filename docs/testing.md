# How ph-intercept is tested

I may have gone a little overboard.

ph-intercept is developed against a suite of about 3,000 tests, all in [`tests/`](../tests), that I run on my own machine before every release: about 2,500 unit and integration tests, more than 400 browser tests, each run in Chromium, Firefox, and WebKit, and about 75 against real ad-blockers and in virtual machines. In CI, CodeQL scans the code, Trivy scans the published image, hadolint checks the Dockerfile, and zizmor checks the workflows. CI doesn't run the test suite yet.

- **Ad-blockers:** every one (Pi-hole, AdGuard Home, Technitium, Blocky, TelltaleDNS) on both sides of 2-player mode, run against fake servers that misbehave on purpose: wrong passwords, rate limits, timeouts, errors, HTML where JSON should be, and truncated replies. Each failure is checked against a request budget, so no failure can make ph-intercept hammer your ad-blocker, and real servers back these up: Pi-hole 2025.02 and 2026.12, AdGuard Home 0.107 and 1.0, Technitium 13 to 15, Blocky 0.28 to 0.39, and TelltaleDNS 0.10 and 0.14. Each release also runs the example composes from earlier releases, unchanged, against real servers
- **Secrets:** marker values in every password, token, and secret file, then every log line (at debug, tracebacks included), API reply, and live event is searched for them
- **Hostile input:** every route and method, cross-site requests, oversized and malformed bodies, path traversal, and every setting given values nobody should set
- **Limits:** reply sizes, live connections, slow and closed tabs, a runaway query log, memory over a busy network, and many screens open at once
- **API and config:** every route, security headers, input validation, environment parsing, the `READ_ONLY`, `HIDE_CLIENT`, and `HIDE_DOMAIN` modes, `ADMIN_KEY`, and a gate that resolves every example compose from earlier releases and checks the result is unchanged
- **2-player mode:** routes, state persistence, and the races between two sides
- **Property tests:** [Hypothesis](https://hypothesis.works) checks rules that must hold for any input, like every ad-blocker reply becoming a well-formed event, a password never showing in a link, and hidden domains staying hidden, with 3,000 generated cases per rule before each release
- **Fuzzing:** [Atheris](https://github.com/google/atheris) throws malformed replies at each ad-blocker's code, Blocky's query log, TelltaleDNS's live stream, scans, and settings, looking for crashes and broken rules
- **Browser:** Playwright tests for page load, canvas sizing, live updates and reconnects, settings persistence, blocked storage, sprite recovery, back-forward cache, and hostile domains and messages reaching the page
- **Sound, the hangar, and gunner mode:** the sound chip models have tests of their own, and sound always ends up on or off, the way its switch says. Ships are saved, trashed, and synced with a server that's slow, full, locked, or gone. Gunner mode is flown with keys, a mouse, and a touchscreen
- **Architectures:** the core tests run inside the built image on all seven architectures (amd64, arm64, arm/v7, arm/v6, 386, riscv64, ppc64le), and the image has run on a real Raspberry Pi Zero 2 W and Raspberry Pi Zero W
- **Platforms:** the Docker compose and every [install guide](README.md), run as written in virtual machines: Docker, Podman, Quadlet, Kubernetes (kind and k3s), Incus, Proxmox VE, NixOS, and TrueNAS, updating steps included
- **Devices:** emulated device profiles and viewports, including Raspberry Pi touchscreens, Fire tablets, iPads, Android tablets, phones, HiDPI displays, 4K, ultrawides, and orientation changes
- **Pixels:** a canvas baseline that hashes rendered scenes, so a drawing regression can't hide behind passing behavior tests
- **Mutation testing:** [mutmut](https://github.com/boxed/mutmut) makes deliberate small bugs across the app's Python code and checks that a test catches each one
- **Docs and listings:** checks that the READMEs, install guides, example composes, the Docker Hub page, and the Unraid and CasaOS listings stay in step

## Running it

The unit and integration tests need only Python and take a few minutes. With Node installed, the sound chip and ship tests run too:

```bash
python3 -m venv .venv
.venv/bin/pip install --require-hashes -r tests/requirements.txt
.venv/bin/python -m pytest tests -n auto -p no:playwright -o addopts= --ignore-glob='tests/test_browser*' --ignore=tests/l3 --ignore=tests/l4 --ignore=tests/l5
```

`tests/run.py` runs everything else. It needs Linux with systemd, Docker, and KVM, and a release run takes about an hour and a half.

---

[Back to the README](../README.md) · [All docs](README.md)
