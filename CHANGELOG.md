# Changelog

All notable changes to ph-intercept are documented here.

---

## [2.0.1] - 2026-12-30

### Fixed

- **Crackling sound on plain `http://` pages**

---

## [2.0.0] - 2026-12-30

Hear your network, draw your own ships, and fly them yourself.

### Added

- **Sound** -- your DNS traffic, played live as music on working models of three consoles' sound hardware, down to the sample compression and reverb. Friendlies play the background music, and baddies are the sound effects. No recordings: every instrument is synthesized from scratch in your browser. Pick a mood: Nebula (two PlayStation SPUs), Deep space (the PlayStation 2's SPU2), or Crystal (the Nintendo 64's RSP). Off until you turn it on, and nothing is downloaded for it until then. See [Sound](docs/using.md#sound).
- **The hangar** -- draw your own ships, add guns and engines, name them, and use them to defend your network. Keep up to 12, with options to export and import them as files. It started from [@Conargle](https://github.com/Conargle)'s [ship creator](https://github.com/Conargle/ph-intercept-ship-creator). See [The hangar](docs/using.md#the-hangar).
- **Gunner mode** -- fly the ship and shoot the blocked queries yourself. Off by default (not on phones or tablets yet). Thanks to [@Harsh-741-hash](https://github.com/Harsh-741-hash) for the PR that got it started. See [Gunner mode](docs/using.md#gunner-mode). ([#66](https://github.com/m00grin/ph-intercept/issues/66), [#78](https://github.com/m00grin/ph-intercept/pull/78))
- **Arwing** -- the ship from Star Fox, drawn by [@andrewmsprague](https://github.com/andrewmsprague). Try it with the Crystal mood and its Star Fox 64 reverb.
- **`ADMIN_KEY`** -- type your key once in a browser to get past `READ_ONLY`, `HIDE_CLIENT`, and `HIDE_DOMAIN` there. Everyone else stays as set. See [Optional settings](README.md#optional). ([#68](https://github.com/m00grin/ph-intercept/issues/68))
- **Settings window** -- sound, 2-player, and the admin key in one place, with the version at the bottom.
- **Tests in the repo** -- the whole suite, about 3,000 tests. See [how it's tested](docs/testing.md).

### Changed

- **Scans** -- the reply time is your upstream server's alone, and the share answered from cache has its own line.
- **Ship selector on short screens** -- it shrinks to fit, so every ship can be picked on a phone held sideways.
- **Dependency bump** -- `anyio` 4.16.0 -> 4.17.0.

---

## [1.8.0] - 2026-12-26

### Added

- **TelltaleDNS** -- a fifth ad-blocker, with live queries, stats, timed pause, list updates, ship scans, and 2-player. Needs TelltaleDNS 0.10 or newer and an API token. See [TelltaleDNS setup](docs/setup/telltale.md). ([#70](https://github.com/m00grin/ph-intercept/issues/70))
- **Read time** -- a new setting in the settings menu for more time to read. Higher levels keep ships and their labels on screen longer and rest your ship lower. The first level is how it's always been. ([#64](https://github.com/m00grin/ph-intercept/issues/64))

### Changed

- **Settings button** -- easier to click or tap, with a little more room around it.

### Fixed

- **Auto-hide with the mouse outside the window** -- the HUD stayed up if the cursor left the window from the HUD. ([#77](https://github.com/m00grin/ph-intercept/issues/77))
- **Settings menu on short screens** -- its top rows were cut off, like on a phone held sideways. It now shrinks to fit.

---

## [1.7.3] - 2026-12-21

### Security

- **BusyBox and SQLite patched** -- the 1.7.2 image shipped with older copies of both, already fixed in Alpine. BusyBox goes to 1.37.0-r35 and `sqlite-libs` to 3.54.1-r1, closing the 6 CVEs scanners flagged.
- **Fresh packages in every release** -- release builds now always download Alpine's latest packages instead of reusing an older build's.

### Changed

- **Dependency bumps** -- `starlette` 1.10.0 -> 1.11.2, `uvicorn` 0.56.0 -> 0.58.0, `idna` 3.21 -> 3.22.

---

## [1.7.2] - 2026-12-17

### Security

- **SQLite 3.54.1** -- the base image's `sqlite-libs` goes from 3.53.4 to 3.54.1, closing the SQLite CVEs scanners flagged in the 1.7.1 image. ph-intercept doesn't use SQLite; it comes with Python's base image.
- **CI** -- CodeQL action updated to v4.39.7, for [GHSA-r4rr-x8p7-qv2x](https://github.com/github/codeql-action/security/advisories/GHSA-r4rr-x8p7-qv2x).

### Fixed

- **HUD buttons lit up at once** -- with the pointer in the top-left corner while the page loaded, every HUD button showed as hovered, and a click there could press a control that wasn't drawn yet.
- **Screen flicker on slow devices** -- a ship's mutation ring could throw an error mid-frame, and the screen went blank for that frame.

### Changed

- **Less load on your ad-blocker** -- the Pi-hole poll asks only for queries it hasn't seen yet, instead of the last 100 twice a second, and the AdGuard Home poll asks for 20 log entries instead of 50.
- **Lighter on the box it runs on** -- ph-intercept's own CPU use with a page open dropped by about a third on a Pi Zero W, a Pi Zero 2 W, and a Pi 4.
- **Faster page loads** -- text files are sent gzipped (`game.js` goes from 224 KB to 51 KB). The star data is smaller (402 KB to 288 KB, without the stars too dim to draw) and only loads when the starfield is showing. Loading the page from a Pi Zero W takes about half the time.
- **Less drawing in the browser** -- backgrounds redraw only when they change, and the CRT power-on effect no longer keeps the whole screen redrawing when it isn't playing. Nothing looks different.
- **Dependency bumps** -- Python 3.15.2 -> 3.15.3 (base image), `uvicorn` 0.55.0 -> 0.56.0, `idna` 3.20 -> 3.21.

---

## [1.7.1] - 2026-12-03

### Fixed

- **Attestation file on the GitHub release** -- 1.7.0's release couldn't take it once published. From 1.7.1 each release carries it; for 1.7.0, see [Verifying a Release](.github/SECURITY.md#verifying-a-release).
- **Docs** -- the NixOS guide is tested on NixOS 26.11, and 2-player state on new Unraid installs lasts until a restart, like on CasaOS.

---

## [1.7.0] - 2026-12-03

1.7 adds ship scans, and guides for running on Podman, Kubernetes, TrueNAS, Proxmox VE, Incus, and NixOS.

### Added

- **Ship scans** -- click or tap a ship to see what your ad-blocker knows about its domain: how often it's asked for, which devices ask, and what blocked it. Works with all four ad-blockers and both sides of 2-player; off with `READ_ONLY`. See [Scanning a ship](docs/using.md#scanning-a-ship).
- **Platform guides** -- Podman, Kubernetes, TrueNAS, Proxmox VE, Incus, and NixOS, in [docs/install](docs/install/podman.md), each with Blocky and updating steps.
- **A Blocky compose** -- on port 4683, next to AdGuard Home's 4663 and Technitium's 4673. See [Blocky setup](docs/setup/blocky.md). The main compose still works for Blocky on 4653.
- **Kubernetes manifest** -- `kubernetes/ph-intercept.yaml`, with the compose file's hardening, usable as a Kustomize base. See [Kubernetes](docs/install/kubernetes.md).
- **Signed build provenance** -- check a release image with `gh attestation verify`. See [Verifying a Release](.github/SECURITY.md#verifying-a-release).
- **Quay mirror** -- releases are also on `quay.io/m00grin/ph-intercept`.
- **Healthcheck in the compose files** -- for Podman, which ignores the one in the image. Nothing changes on Docker.

### Changed

- **Shorter README** -- the longer docs moved to [docs/](docs/README.md). Old links to README sections still work.
- **Read-only and one CPU on CasaOS and Unraid** -- like the compose files. Existing Unraid installs keep their own settings.
- **httpx 0.29.0 and uvicorn 0.55.0**

### Fixed

Most of these came up in deeper rounds of testing. Every release now runs against real Pi-hole, AdGuard Home, Technitium, and Blocky servers, and for this one each install guide was also run as written in a virtual machine of its platform, and the tests ran inside the image on all seven architectures. Hypothesis property tests and an Atheris fuzzer throw odd settings and replies at the code, and mutation testing plants small bugs to check the tests catch them.

- **AdGuard Home: empty stats right after a login** -- a 1.6.0 bug. Requests sent during a login now wait for it.
- **AdGuard Home: live feed could stop for an hour when daylight saving time ended** -- with `TZ` set, its times were read as UTC.
- **2-player switch on a read-only container** -- gave a server error. It now works until the next restart.
- **Untrusted HTTPS certificates blamed `BLOCKER_URL`** -- the log now says the certificate isn't trusted and points to `BLOCKER_VERIFY_SSL`.
- **Older `*_VERIFY_SSL` ignored next to `BLOCKER_URL`** -- it now applies from the start.
- **Player 2's older settings for a different ad-blocker ignored without a word** -- the log now says to use `BLOCKER2_URL`.
- **A `[` or `]` in a URL setting stopped startup** -- the setting is now named in an error or warning.
- **Setup docs** -- Blocky's `statistics` setting needs Blocky 0.32 or newer, and its log folder has to belong to Blocky's user. Technitium token users leave out the password, and Technitium's MySQL, PostgreSQL, and SQL Server log apps need their own settings.
- **Smaller fixes** -- blank ship labels, a stray space in `BLOCKER_URL`, and odd replies from ad-blockers, found by fuzzing.

### Security

- **Password in a URL without `http://` showed in the settings-menu link** -- it's now left out.
- **The app can't change its own code** -- the code belongs to root and is read-only to the app.
- **The SBOM lists Alpine's system packages** -- not only the Python ones.
- **CI** -- workflows checked with zizmor, and no git credentials left behind after checkout.

---

## [1.6.0] - 2026-11-22

1.6 adds Blocky as a fourth supported ad-blocker, alongside Pi-hole, AdGuard Home, and Technitium. The two sides of 2-player can now run different ad-blockers, and one set of `BLOCKER_*` settings works for all four. Settings from earlier releases keep working.

This is also the most tested release yet: about 1,500 tests, with the browser tests run in Chromium, Firefox, and WebKit. They run ph-intercept against fake ad-blockers that time out, reject logins, or send malformed replies, feed it hostile settings and requests, and keep it running on a busy network. The bugs they turned up are fixed here, (hopefully) before anyone ran into them. The tests run on my machine for now; I'm working on adding them to this repo, with CI, in a future release.

### Added

- **Blocky support** -- Blocky has no API for recent queries, so ph-intercept reads its CSV query log (`queryLog.type: csv`) from a read-only mount; stats and controls use Blocky's REST API, and the settings-menu link opens Blocky's own page. For now ph-intercept has to run on the same machine as Blocky: with Blocky elsewhere, stats and controls work, but no ships appear. See [Blocky setup](docs/setup/blocky.md).
- **2-player with two different ad-blockers** -- for example, Pi-hole on the left and AdGuard Home on the right, each with its own name, icon, timed-disable choices, and settings-menu row. Labels the two sides share use a word that fits both, such as LISTS. Set up the second one with `BLOCKER2_URL` and its login. See [Local 2-Player Mode](docs/two-player.md).
- **One set of settings for every ad-blocker** -- `BLOCKER_URL` (the address you open in a browser), `BLOCKER_PASSWORD`, and `BLOCKER_USERNAME` or `BLOCKER_TOKEN` where needed. ph-intercept detects which ad-blocker is at that address; if none matches, or `BLOCKER_TYPE` names a different one, that side doesn't start and the log says why. See [Configuration](README.md#configuration).
- **Ignore lists for both sides or one** -- `IGNORE_DOMAINS` and `IGNORE_CLIENTS` for both sides, `BLOCKER_IGNORE_*` and `BLOCKER2_IGNORE_*` for one.
- **Docker secrets** -- passwords, tokens, and usernames can be read from a file with `*_FILE`, for example `BLOCKER_PASSWORD_FILE=/run/secrets/blocker_password`, with the older setting names too.
- **Startup banner and report** -- the log opens with the ph-intercept ship drawn in text, the version, and the log level, then a line per player: the ad-blocker it found, its address (passwords removed), and the settings it used. A side that can't start says why. Passwords and tokens are never printed.
- **`LOG_LEVEL`** -- `info` (the default), `debug` for troubleshooting, `warning` for problems only, or `error`.
- **SBOM** -- release images now carry a list of the packages inside them: the Python packages and runtime. Alpine's own system libraries aren't listed yet. See [SECURITY.md](.github/SECURITY.md#verifying-a-release).
- **More places to get the image** -- releases are also published, unchanged, to Codeberg and GitLab. The README shows how to build from a signed release tag.

### Changed

- **Faster, calmer first start** -- while the ad-blocker is still starting, ph-intercept logs one waiting line, retries after 1 second and then a little longer each time (up to 15), and logs `● detected after 6 s` when it answers. Before, it waited 5, 10, 20, then 40 seconds and logged every try. If it stays silent, the log adds a reminder after 1, 2, 4, 8, and 16 minutes, then every 15. An AdGuard Home still in its first-run setup is waited for too.
- **Quieter log** -- the web server no longer logs each request, so stats polls and health checks don't bury real messages. Ad-blocker messages match the startup report, for example `P2  AdGuard Home: login rejected...`, with one more line when the problem clears.
- **Simpler example composes** -- one `compose.yaml` works for all four ad-blockers. The AdGuard Home and Technitium guides keep a ready-to-copy compose and cover only what's specific to them.
- **Read-only screens hide the list-update arrows** -- they can't be used with `READ_ONLY` on; the list counts stay.
- **Each ad-blocker's own word for its lists** -- GRAVITY (Pi-hole), BLOCKLIST (AdGuard Home, which read FILTER before), BLOCK LIST (Technitium), DENYLIST (Blocky), or LISTS for a mixed pair.
- **Technitium's own timed-disable choices** -- 1, 5, and 30 minutes, 1 hour, and off, from Technitium's own menu, in place of Pi-hole's 10 seconds, 30 seconds, and 5 minutes. On very short screens, a long menu shrinks its rows or overlaps the HUD instead of running off the screen.
- **Reproducible image builds** -- every Python package, indirect ones included, is installed from a lock file with exact versions and checksums, and the base image is pinned by digest. Before, two builds of the same release could differ.
- **Official ad-blocker icons** -- each one is drawn exactly from its project's own artwork.
- **Docs** -- the README lists the tested versions (AdGuard Home 0.107.52 and newer, Technitium 13 and newer, with 11 and 12 partly, and Blocky 0.28 and newer) and the new log lines, and [SECURITY.md](.github/SECURITY.md) explains how to verify a release and how the build machine is locked down. The CasaOS app, awaiting review in its store, uses the new settings.

### Security

- **Passwords stay out of URLs and logs** -- found by tests that put a marker in every credential and search all output for it. Passwords in URLs (`http://user:pass@host`) are removed from logs, messages, and links; Technitium logins send credentials in the request body instead of the URL; and the HTTP library can't log request URLs.
- **Request size limit** -- request bodies over 64 KB are refused before they're read.
- **`RETURN_URL` can't run a script** -- the `javascript:` check could be bypassed with a leading space, tab, or control character. URLs are now read the way browsers read them, `vbscript:`, `data:`, and `blob:` are refused too, and a refused URL logs a warning.
- **Limits on replies and connections** -- replies from an ad-blocker are cut off past 64 MB, and live connections are capped at 100 per player, both far above real use.
- **Security headers on errors** -- unexpected server errors now carry the same security headers as every other response.

### Fixed

- **Pi-hole login retries could overload Pi-hole** -- after a failed or slow login, ph-intercept retried on every poll, and on a slow Pi the abandoned logins piled up and pinned its CPU. A failed login now waits 2 seconds, doubling up to 30 (60 after a rate limit), on both sides of 2-player, and a login gets 10 seconds to finish. Tracked down with [@Plxprs](https://github.com/Plxprs) in [#59](https://github.com/m00grin/ph-intercept/issues/59). Thank you!
- **AdGuard Home and Technitium login retries** -- after a failed login, Technitium retried on every poll, and AdGuard Home sent the password with every request (the same cost as [#58](https://github.com/m00grin/ph-intercept/issues/58)). Both now back off like Pi-hole: on real servers, a wrong password went from about 60 login attempts in 20 seconds to 4. AdGuard setups without login sessions still use Basic Auth, but stop once it's refused.
- **Technitium releases before 15** -- stats and ships stayed empty, because these releases only accept the API token as a parameter. Tested on 11.5 through 15.6.
- **Every open screen added load on the ad-blocker** -- each page fetched stats on its own, so six screens in 2-player meant up to 18 API calls a second to each ad-blocker. Stats are now shared: one fetch a second per player, no matter how many screens are open.
- **2-player wouldn't start with a slow second ad-blocker** -- its login check gave up after 1.5 seconds, less than a Pi-hole on a Pi Zero W needs; it now waits 10.
- **First queries missing after an empty query log** -- with Pi-hole, AdGuard Home, or Blocky, the first real queries after connecting to an empty log were taken for old history and never shown.
- **A screen that stopped reading kept its connection forever** -- the signal to reconnect couldn't fit in its full queue, and a page that disconnected right after connecting was never released. Both are released properly now.
- **Some log lines never appeared** -- info and debug lines from the ad-blocker code went to a logger with no output.
- **Unknown `PROVIDER` could break the startup report** -- it now runs as Pi-hole throughout, as the warning says, and spaces around the value are ignored.
- **Blank or misspelled background settings** -- a blank or unknown `BG_MODE` showed no background, and a `BG_IMAGE` of only spaces turned on image mode with no image. Blank now means the default, an unknown value (`SKY_PRESET` too) logs a warning and uses the default, and an invalid `BG_IMAGE` is ignored with a warning.
- **`/bg/` without a background folder** -- returned a server error instead of "not found".
- **Malformed Technitium replies** -- valid JSON that wasn't an object could break the blocking toggle.

### Upgrading

Nothing to change. Every setting from earlier releases still works exactly as before, and wins if an older and a newer name are both set. See [Older settings](README.md#older-settings). On Unraid, new installs use the new setting names; existing installs keep theirs.

---

## [1.5.8] - 2026-11-21

A fix for AdGuard Home users, found by [@21mtd](https://github.com/21mtd) in [#58](https://github.com/m00grin/ph-intercept/issues/58). They noticed AdGuard Home working hard whenever ph-intercept was open (a load average jumping from 1 to 6 on a low-powered box) and tracked it to ph-intercept's requests. Thank you!

### Fixed

- **High AdGuard Home CPU use while the dashboard is open** -- ph-intercept used Basic Auth, so AdGuard Home re-verified the login on every request with a deliberately slow password check (bcrypt), several times a second per open page. ph-intercept now logs in once and reuses the session, like the AdGuard web UI does, and logs in again only when AdGuard asks. In testing, AdGuard Home's CPU use dropped from about 23% of a core to under 1%, with no change to how live the dashboard is. Setups where login gives no session (AdGuard with no users, or a reverse proxy that only accepts Basic Auth) fall back to Basic Auth, so nothing needs to change. Reported by [@21mtd](https://github.com/21mtd) in [#58](https://github.com/m00grin/ph-intercept/issues/58).

### Changed

- **Docs** -- the README links the [live demo](https://ph-intercept.com/demo/).
- **CI** -- CodeQL action updated to v4.39.4.

---

## [1.5.7] - 2026-11-18

ph-intercept's first outside contribution! The four new settings below come from Mattheus ([@tioan](https://github.com/tioan)), who wrote up how ph-intercept behaves on shared screens in [#53](https://github.com/m00grin/ph-intercept/issues/53) and then built every piece of it in four small, careful PRs. All four are off by default, so nothing changes until you turn them on. Thank you, Mattheus!

Also new since 1.5.6: ph-intercept is in **Unraid Community Apps** (search "ph-intercept" in the Apps tab; the template includes the new settings), and there's a **live demo at [ph-intercept.com](https://ph-intercept.com)**, the real dashboard running on made-up traffic in your browser, in Pi-hole, AdGuard Home, and Technitium versions.

### Added

- **`READ_ONLY` for wall displays and shared pages** -- set it to `true` and the server refuses anything that would change your DNS server (the blocking toggle, filter/gravity updates, 2-player mode) with a 403, while status and stats keep updating. The HUD leaves those controls inert. Until now, anyone who could open the page could turn blocking off. By [@tioan](https://github.com/tioan) in [#55](https://github.com/m00grin/ph-intercept/pull/55).
- **`HIDE_CLIENT` keeps client names out of the browser** -- the server drops each query's client name or IP before sending it, so it can't be read from the page or the browser's network tab, and the in-app `CLIENT` toggle is hidden. By [@tioan](https://github.com/tioan) in [#54](https://github.com/m00grin/ph-intercept/pull/54).
- **`HIDE_DOMAIN` sends opaque tokens instead of domains** -- every domain is replaced with a token before it reaches the browser (HMAC-SHA256 with a fresh random key at each start, so tokens can't be matched against a list of common domains). Repeat queries still group into tiers; domain labels, the letters on a kill, and the `DOMAIN` toggle are left out. `*_IGNORE_DOMAINS` still matches the real domain. By [@tioan](https://github.com/tioan) in [#57](https://github.com/m00grin/ph-intercept/pull/57).
- **`PIHOLE_IGNORE_CLIENTS`, `ADGUARD_IGNORE_CLIENTS`, `TECHNITIUM_IGNORE_CLIENTS`** -- like `*_IGNORE_DOMAINS`, but for whole clients: comma-separated regex patterns matched against the client name and IP (just the IP for Technitium, which logs no name). Queries from a match spawn no ships. Handy for uptime monitors or the box the dashboard runs on. By [@tioan](https://github.com/tioan) in [#56](https://github.com/m00grin/ph-intercept/pull/56).
- **New logo and intro** -- a new logo, favicon, and iOS home-screen icon, and a new intro: the flagship flies through, burns its thrusters, and warps out into the live background. With "reduce motion" on, the intro is a still title card. Dashboards that link to `/static/icons/favicon.svg` get the new logo.

### Changed

- **True black background** -- the page background is now `#000` (was `#08080b`), so nothing shows through before the background draws.
- **Smaller star data** -- the starfield's star file drops from 452 KB to 402 KB by removing notes the app never read.
- **Docs** -- the README now names the star data's license (HYG Database, CC BY-SA 4.0). New SVG logos in `docs/brand/` for dashboards and icon sets. New contributing guide, code of conduct, pull request template, and feature request form, plus status badges on the README. The Docker Hub page now loads its images from ph-intercept.com, which keeps it under Docker Hub's size limit without dropping any setup steps.
- **CI** -- workflow tokens now default to no permissions, and new checks fail when the Unraid template or the CasaOS/ZimaOS app falls out of step with the code (a renamed setting, a wrong default or port, and for Unraid, any missing setting).

---

## [1.5.6] - 2026-11-14

### Added

- **ph-intercept is now on [Docker Hub](https://hub.docker.com/r/m00grin/ph-intercept)** -- `docker pull m00grin/ph-intercept` works from this release on, and it's easier to find from Docker Hub search, Portainer, and other tools that browse Docker Hub. It's the same image as `ghcr.io/m00grin/ph-intercept`, with the same tags and platforms, so existing setups don't need to change. The Docker Hub page carries the full setup for Pi-hole, AdGuard Home, and Technitium. `:develop` stays on GHCR only.
- **Bug report form** -- new issues ask for the DNS server, image tag, platform, and the `docker logs` lines that name most setup problems. Questions and ideas go to Discussions, security reports to the private advisory form.

### Fixed

- **HUD stats overlapping on mid-width screens** -- between roughly 960 and 1125 px wide (small laptops, tablets in landscape) the four STATS numbers ran into each other, and two columns could overlap below that. Columns are now fitted to the numbers actually on screen, so the HUD shows as many as fit and drops one before anything collides. Applies to both players in 2-player mode.
- **Counts just under a million** briefly showed as `1000.00K`; they now switch to `1.00M`.

### Changed

- **Docs** -- a live demo GIF, a background gallery, and sharper 2x screenshots throughout. The AdGuard and Technitium guides now link to the main README for gameplay and list only what differs for their provider. Each README gained Troubleshooting and Privacy sections. The Docker Hub page carries all three providers' setup steps, so Docker Hub readers aren't sent to GitHub to install.
- **Font license included** -- the bundled fonts (IBM Plex Mono, Orbitron, Press Start 2P) now ship with their SIL Open Font License text, as the license requires.

---

## [1.5.5] - 2026-11-07

### Security

- **Other websites can no longer control your DNS server through ph-intercept** -- any page you visited could send a background request that turned blocking off, started a gravity/filter update, or changed 2-player mode. Cross-site requests to those controls are now refused. Scripts and integrations that call the API directly (curl, Home Assistant) work as before.

### Fixed

- **`linux/arm/v6` image crashing on ARMv6 boards** -- 1.5.4's arm/v6 image shipped an ARMv7 build of MarkupSafe, which ARMv6 CPUs (Raspberry Pi Zero, Zero W, Pi 1) can't run. arm/v6 now uses MarkupSafe's pure-Python build, the same as `linux/386`. Other platforms are unchanged.
- **AdGuard timed disables surviving a restart** -- timed disables now use AdGuard Home's own timer. Previously the timer only lived inside ph-intercept, so restarting or updating the container mid-disable (for example during TOMORROW) left protection off. The HUD countdown now shows for AdGuard too.
- **2-player mode using up Pi-hole logins** -- turning on local 2-player mode with Pi-hole left a session open on the second Pi-hole every time, and Pi-hole allows 16 by default. If Pi-hole is rate-limiting logins, the message now says so instead of pointing at the password.
- **Blank screen when browser storage is blocked** -- for example when ph-intercept is embedded in a dashboard on another hostname with third-party cookies blocked. The game now starts regardless.
- **Malformed API requests** now get a 400 instead of a server error.

### Changed

- **Setup problems are now logged** -- a wrong password, an unreachable server, a wrong URL, a missing Technitium query-log app, or an unrecognised `PROVIDER` each log one clear warning to `docker logs`, plus one line when it recovers. Passwords and tokens are never logged.
- **Base image bumped to Python 3.15** (`python:3.15-alpine3.24`). The image is about 7 MB larger, from upstream's 3.15 base.
- **Docs** -- the Pi-hole README now lists the `PIHOLE2_*` variables, and the page description names the active provider.

---

## [1.5.4] - 2026-11-07

### Security

- **Bundled CA certificates refreshed** -- the image now ships `certifi` 2026.10.19 or later, which drops the `emSign ECC Root CA - G3` root whose intermediate CAs had compromised keys ([GHSA-6q48-6c7w-9gw2](https://github.com/advisories/GHSA-6q48-6c7w-9gw2)). Only affects HTTPS connections to your DNS server with certificate verification on.
- **GitHub Actions pinned to commit SHAs** across all workflows, so a moved upstream tag can't change what runs in CI.

### Changed

- **Dependency bumps** -- `starlette` 1.6.0 -> 1.10.0, `uvicorn` 0.52.4 -> 0.54.0.
- **Main README compose example** now uses `intercept_net`, finishing the 1.5.3 network rename. Docs only, no functional change.

---

## [1.5.3] - 2026-09-01

### Security

- **Base image packages upgraded at build time** -- `apk upgrade --no-cache` now runs during the Docker build (replacing an unpinned `pip install --upgrade pip` step), pulling in Alpine's fixed `libssl3`/`libcrypto3` and `sqlite-libs` packages and closing out several openssl and SQLite CVEs flagged against the published image.
- **Container root filesystem is now read-only** (`read_only: true`) across all three compose files (main, AdGuard Home, Technitium).
- **Dropped unused `contents: write` permission** from the publish workflow.

### Changed

- **Dependency bump** -- `uvicorn` 0.52.3 -> 0.52.4.
- **De-duped `latest` tag application** on tagged releases in the publish workflow.
- **Example custom network renamed** `dns_net` -> `intercept_net` across READMEs and compose examples for consistency. Docs only, no functional change.

---

## [1.5.2] - 2026-08-17

### Added

- **`linux/ppc64le` build** -- added to the multi-arch image.
- **Container healthcheck** -- polls `/api/2p/status` every 30s so a wedged process gets restarted.

### Changed

- **Smaller image** -- base bumped to `python:3.14-alpine3.24`; stripped `tkinter`, `idlelib`, `turtledemo`, `pydoc_data`, and `apk` from the image after install.
- **`requirements.txt` bind-mounted** during build instead of copied into a layer.
- **Graceful shutdown capped at 2s** (`--timeout-graceful-shutdown 2`) so `docker compose down` doesn't hang on a slow container.
- **Dependency bumps** -- `starlette` 1.4.1 -> 1.6.0, `uvicorn` 0.52.1 -> 0.52.3.
- **HUD strip extracted from `render()`** into `static/js/hud.js`; P1/P2 game state collapsed into shared player objects. Internal refactor, no behavior change.

### Security

- **`uvicorn` `Server` header dropped** from HTTP responses to reduce fingerprinting.

---

## [1.5.1] - 2026-07-04

### Added

- **CRT filter** -- a selectable retro CRT overlay effect. Toggle it from the in-game settings menu. Thanks to [@andrewmsprague](https://github.com/andrewmsprague) for the idea.
- **HUD auto-hide** -- the HUD strip slides away when idle and returns on interaction (touch-compatible). Toggle it from settings.
- **In-app background picker** -- switch the background live from the settings menu (starfield, nebula, outrun, dark, or a custom image), with a sky-preset submenu for the starfield. Your pick is remembered per-browser; the compose/env values remain the default, so existing deployments are unchanged.
- **`outrun` background** -- an animated synthwave scene. Pairs well with the CRT filter.

### Changed

- **`dark` background** -- now renders true black instead of the previous dark grey.

---

## [1.5.0] - 2026-07-03

### Added

- **Technitium DNS support** (`PROVIDER=technitium`): live query feed, stats, and blocking control (toggle, timed disable, force block-list update). Token or user/password auth. Requires the Query Logs (Sqlite) DNS app. See the [Technitium guide](technitium/README.md). Thanks to [@ArcticSlayy](https://github.com/ArcticSlayy) for the code headstart on Technitium support.
- **Technitium local 2-player mode** via `TECHNITIUM2_URL` + `TECHNITIUM2_TOKEN`.

---

## [1.4.0] - 2026-06-30

### Added

- **Local 2-player mode** -- two DNS instances side by side in split-screen, each with its own events, stats, and controls. Pairs two Pi-holes (`PIHOLE2_URL` / `PIHOLE2_PASSWORD`) or two AdGuard Home instances (`ADGUARD2_URL` / `ADGUARD2_USERNAME` / `ADGUARD2_PASSWORD`). Enable it from the in-game 2-player panel.

### Changed

- **Crisp rendering under fractional display scaling** -- canvases render at device-pixel resolution, so scaling like Windows 150% no longer looks blocky.

### Fixed

- **Ground crew during timed disables** -- the 30-second crew-emerge timer was reset by the live countdown, so crew never appeared for timed disables. Now tracked from when blocking turns off.
- **Resize while docked** -- docked ships and crew stay on the carrier instead of drifting off when the window is resized.
- **Ship-menu SELECT tap target** -- enlarged to match the visible control.

### Infrastructure

- Bumped `starlette` to 1.3.1 and `uvicorn` to 0.49.0.

---

## [1.3.4] - 2026-05-27

### Security

- **Pinned all dependencies** -- `starlette==1.1.0` (patches a vulnerability disclosed 2026-05-27), `uvicorn==0.48.0`, `httpx==0.28.1`, `jinja2==3.1.6`. Previously the image was built against unpinned versions, so affected builds should pull the updated image.

---

## [1.3.3] - 2026-05-12

### Fixed

- **Image pull failure** -- the cleanup action (`actions/delete-package-versions`) was deleting platform-specific manifests that make up multi-architecture images, leaving the manifest index pointing to missing digests. Switched back to `dataaxiom/ghcr-cleanup-action` which is multi-arch aware and skips manifests referenced by a tagged image. Provenance attestation (`mode=max`) restored. Sorry, I'm still learning!

---

## [1.3.2] - 2026-05-11

### Fixed

- **Image pull failure** -- disabled provenance attestation. (Wrong fix -- see 1.3.3.)

---

## [1.3.1] - 2026-05-11

### Fixed

- **Image pull failure** -- downgraded provenance from `mode=max` to `mode=min`. (Wrong fix -- see 1.3.3.)

---

## [1.3.0] - 2026-05-11

### Added

- **AdGuard Home support** -- ph-intercept now works with AdGuard Home. A dedicated `adguard/compose.yaml` and `adguard/README.md` are included; drop it in alongside your existing AdGuard Home instance, fill in your URL and credentials, and go. Pi-hole behavior is unchanged. Thanks to [@matthijsbro](https://github.com/matthijsbro) (dnsshooter) for the code headstart on AdGuard support.
- **Timed disable for AdGuard** -- the shield menu offers six durations: 30 sec, 1 min, 10 min, 1 hr, until tomorrow (seconds until midnight, computed at click time), and indefinite. The server auto-re-enables protection after the chosen duration.
- `ADGUARD_IGNORE_DOMAINS` -- comma-separated regex patterns; matching domains are filtered from the event stream and spawn no ships. Same behavior as `PIHOLE_IGNORE_DOMAINS`.

### Changed

- HUD GRAVITY panel is labelled **FILTER** for AdGuard. Gravity/filter rule count formatting improved for both providers -- comma-separated below 100K, consistent K/M decimal precision above.
- Provider icon, dashboard link, and settings panel label adapt to the active provider.
- `shadowBlur` removed from entity client and domain text rendering -- measurable frame-rate improvement, particularly on lower-end hardware.

### Fixed

- **Intercept menu hover hitbox** -- hover detection used `<=` on the right and bottom edges, causing a one-pixel overlap into the adjacent slot.

---

## [1.2.0] - 2026-05-10

### Added

- **Three new ships**: Serenity, Normandy, and the Planet Express Ship.
- **Expanded ship menu** -- now shows 8 slots in a 4×2 grid (compact screens: 2×4), replacing the old single-row 4-slot layout.
- **Sleep-detection timer** -- a `setInterval` now monitors `Date.now()` for jumps and invalidates the sprite cache on machine wake. This covers the remaining blind spot where neither `visibilitychange` nor `window focus` fires (tab already focused when the machine sleeps).

### Changed

- Carrier expanded to accommodate the new ships.

### Fixed

- **Drone missile tracking** -- missiles now re-compute heading toward the target's live position every frame. Previously the bearing was locked at fire time, causing drones to miss enemies that had moved.

### Visual

- Enterprise bitmap extended; nacelle positions and impulse drive flare adjusted. Impulse drive now renders in fire colors (orange/red) instead of blue. Thanks to [@andrewmsprague](https://github.com/andrewmsprague) for the NCC-1701 impulse drive tips.
- Drone explosions tuned: 80→50 particles, smaller radii, 1300ms→900ms duration, tighter blast rings.
- `dimColor` opacity raised across all ships for better visibility when docked in the carrier menu.
- Gravity update arrow larger.
- Splash screen tagline minimum font size bumped from 11 to 12 px.

### Infrastructure

- Docker base image switched from `python:3.14-slim` to `python:3.14-alpine3.23`, meaningfully reducing image size.
- `PYTHONDONTWRITEBYTECODE=1` and `PYTHONUNBUFFERED=1` added to the image environment.
- `pip`, `setuptools`, and `wheel` removed from the final image layer.
- Non-root user now created with `-H` (no home directory) and `-s /sbin/nologin` (no login shell).

---

## [1.1.6] - 2026-05-09

### Fixed

- **Sprite visibility after foreground idle** -- enemy and friendly bitmaps could become invisible if the browser window stayed open and focused while the machine was inactive. When no tab switch or minimize occurs, `visibilitychange` never fires; the browser can still silently reclaim GPU-backed offscreen canvas memory. The sprite cache is now also invalidated on `window focus` so sprites are rebuilt when the user returns.

---

## [1.1.5] - 2026-05-09

### Security

- Container now runs as a non-root user (uid 1000) with ownership scoped to `/app`.
- All Linux capabilities dropped via `cap_drop: ALL` in `compose.yaml`.
- Hadolint Dockerfile linting added to the CodeQL workflow; findings surface in the GitHub Security tab on tagged releases.

### Added

- `PIHOLE_IGNORE_DOMAINS` -- optional comma-separated regex patterns; matching domains are filtered from the event stream and spawn no ships. Case-insensitive. Example: `.*\.local$,.*\.internal$`. Thanks to [@jamespo](https://github.com/jamespo) for the idea.

### Changed

- Switched from FastAPI to Starlette, reducing dependencies and improving compatibility across ARM architectures.
- Docker build now targets six platforms: `linux/amd64`, `linux/arm64`, `linux/arm/v7`, `linux/arm/v6`, `linux/386`, `linux/riscv64`.

### Visual

- Settings button bars now explode into three independently floating animated lines when the menu opens, with staggered spring transitions on open and a crisp snap-back on close.
- Clicking inside an open menu no longer closes it; only clicks outside dismiss it.
- Ship menu hover now correctly highlights only one slot at a time.
- Splash screen: black fill on first paint prevents a white flash; text centering corrected for the PH and tagline elements; resize skips if dimensions are unchanged.

---

## [1.1.4] - 2026-05-07

### Fixed

- **Pi-hole v6 passwordless mode** -- authentication now checks the `session.valid` flag rather than sid presence, so instances with no password set are handled correctly. Thanks to u/Xanderlicious for the report.
- **Pi-hole v6 query status coverage** -- EDE-blocked queries (string status `"EDE"`, integer status 18) are now counted as blocked; cached-stale queries (status 17) are now counted as cache hits. The stale `"BLACKLIST"` string status has been removed.
- **Carrier state race** -- the carrier now correctly departs if blocking is re-enabled before it finishes arriving (triggered by a rapid external toggle or returning from a backgrounded tab).
- **Pihole mode exit race** -- if `enterPiholeMode` was called while the exit animation timer was still pending, the game would bail out and stay dead. The timer is now cancelled and the game restarts cleanly.
- **Starfield degradation** -- if `stars-lite.json` fails to load, the starfield now falls back gracefully instead of getting stuck before rendering.
- **Background image injection** -- `BG_IMAGE` is now validated as a local path or `http(s)://` URL before being written into CSS; character encoding expanded to cover `"`, `'`, and `\`.

### Security

- Added `Content-Security-Policy` and `Referrer-Policy` response headers.
- Block timer values submitted via the API are now validated as positive integers server-side; invalid or negative values are discarded.
- Pi-hole dashboard link (HUD and settings menu) now validates `https?://` before calling `window.open`.
- ESC navigation now explicitly rejects `javascript:` and `data:` scheme values in `RETURN_URL`. Other schemes remain supported.

### Docs

- `RETURN_URL` documentation in README and `compose.yaml` updated to clarify the full range of accepted URL schemes.
- Meta description added to the page `<head>`.

### Visual

- Enemy sprites are now rendered with `imageSmoothingEnabled` on, reducing jaggies when rotated.

### Housekeeping

- Added `.dockerignore` to keep build contexts lean.
- Trimmed `uvicorn[standard]` to bare `uvicorn`, removing unused high-throughput extras and reducing the image size.
- `query_poller` tick errors are now logged at debug level instead of being silently swallowed.

---

## [1.1.3] - 2026-05-07

### Fixed

- **Domain Management blocks** -- domains blocked via Pi-hole's exact denylist now correctly intercepted as enemies. Thanks to [@AzuraLemonade](https://github.com/AzuraLemonade).
- **Embedding** -- removed the `X-Frame-Options: DENY` header; PH Intercept can now be embedded in external dashboards. Thanks to [@AzuraLemonade](https://github.com/AzuraLemonade).

---

## [1.1.2] - 2026-05-07

### Fixed

- **Game loop revival on tab switch** -- switching away from the tab and back could leave the canvas permanently blank until a page refresh. Browsers can freeze or drop a pending `requestAnimationFrame` callback when a tab is backgrounded; the visibility-restore handler now cancels and reschedules the rAF loop so it always resumes correctly.
- **Release notes scope** -- GitHub releases now show only the current version's changelog section instead of the full history.

---

## [1.1.1] - 2026-05-07

### Fixed

- **Sprite visibility after sleep/wake** -- entity sprites (friendlies and baddies) could become invisible after the computer slept and resumed. The browser silently clears off-screen canvas pixel data on resume; the sprite cache is now invalidated on visibility restore so sprites are rebuilt on next use.

---

## [1.1.0] - 2026-05-06

### Added

- **Settings menu** -- hamburger button in the HUD opens an on-canvas panel for display options and links. The Pi-hole dashboard link has moved here from its previous fixed position in the HUD. Choices are persisted to `localStorage`.
- **Client label display** -- entities can now show the requesting client (IP or hostname) as a label above the domain. Toggle it on from the settings menu.
- **Display toggles** -- show/hide friendly entities, domain labels, and client labels independently via the settings menu.
- **`PIHOLE_VERIFY_SSL` env var** -- set to `"false"` if your Pi-hole uses HTTPS with a self-signed certificate. Defaults to `"true"`. See `compose.yaml` for usage. Thanks to [@hassan-odimi](https://github.com/hassan-odimi) for the idea.
- **Improved mobile display** -- `viewport-fit=cover` and `env(safe-area-inset-bottom)` for better layout handling on mobile devices.
- **Memory limit** in `compose.yaml` (256 MB cap).

### Performance

- **Sprite cache** -- pixel-art bitmaps are now pre-rendered with shadow/glow to an `OffscreenCanvas` once per unique (sprite, color, glow) combination. Each frame uses a single `drawImage` call per entity instead of many shadow-blurred `fillRect` calls, significantly reducing per-frame canvas overhead at higher entity counts. This should make the game noticeably smoother across a wider range of hardware.

### Fixed

- **Drone re-dock behavior** -- drones now re-dock when 1 or fewer enemies remain on screen. Previously they would not dock until the screen was completely clear.
- **Drone targeting zone** -- drones were targeting entities anywhere on screen, including near display edges. Target selection is now clamped to the safe playfield area.
- **Friendly entity tiers** -- allowed entities were not incrementing their hit count, so friendly sprites were always stuck at tier 1 regardless of repeat queries. Friendlies now correctly display tier 2 and tier 3 sprites when the same domain appears multiple times while on screen.
- **Friendly entity brightness** -- friendly entity sprites are slightly dimmed for a cleaner overall look alongside blocked entities.
- **Background image injection** -- double-quotes in `BG_IMAGE` paths are now percent-encoded before being placed in the CSS `url()`, preventing broken styles with certain paths.
- **HUD panel overflow** -- INTERCEPT, GRAVITY, and SHIPS panels now clip their content to their own bounds, preventing edge-case draw bleed into adjacent panels.
- **SSE reconnect** -- the event stream reconnect delay now backs off exponentially on repeated failures (starting at 3 seconds, doubling up to 60 seconds max) and resets on a successful connection. Reduces noise when Pi-hole is temporarily unreachable.

### Security

- Added `X-Content-Type-Options: nosniff` and `X-Frame-Options: DENY` response headers.
- Internal exception details from `toggle_blocking` and `trigger_gravity_update` are no longer forwarded to the client. A generic error is returned and the full traceback is logged server-side. (Flagged by CodeQL.)

### Removed

- DSO cluster and galaxy rendering code from `dso-render.js`. This was removed to prevent potential ugly gradient renders bleeding into the background. The starfield is unaffected.

---

## [1.0.0] - 2026-05-04

Initial public release.
