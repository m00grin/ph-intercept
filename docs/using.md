# Using ph-intercept

## Entities

Each DNS query spawns an entity. Tier scales with how many times that domain has queried while the entity is still on screen:

**Allowed queries:** friendly ships crossing the screen; cached answers fly faster.

<img width="800" alt="Friendly ships for allowed queries, including a heavy transport and a capital ship" src="https://raw.githubusercontent.com/m00grin/ph-intercept/main/docs/friendlies.png" />

| Tier | Condition | Shape | Color |
|------|-----------|-------|-------|
| 1 | First query | Rounded shuttle · Delta wing · X-wing | Green · Blue · Lime |
| 2 | Queried again while on screen | Heavy transport | Cyan |
| 3+ | Three or more queries while on screen | Capital ship | Gold |

**Blocked queries:** enemies the ship targets and destroys. A domain blocked again while on screen mutates to the next tier.

<img width="800" alt="Targeted enemies for blocked queries: crab (tier 1), heavy drone (tier 2), boss (tier 3)" src="https://raw.githubusercontent.com/m00grin/ph-intercept/main/docs/enemies.png" />

| Tier | Condition | Shape | Color |
|------|-----------|-------|-------|
| 1 | First block | Crab invader · Squid | Red |
| 2 | Blocked twice | Heavy drone | Orange |
| 3+ | Three or more | Boss | Purple |

Ship weapon color tracks tier: green for tier 1, cyan for tier 2, gold for tier 3+.

---

## Scanning a ship

Click or tap any ship to scan it: a reticle locks on, and a panel shows what your ad-blocker knows about its domain.

<img width="800" alt="A scan of stats.wp.com, a blocked tracker: four queries from a phone, a tablet, and a laptop, and the block list that caught it, while the ship fires at the locked target" src="https://raw.githubusercontent.com/m00grin/ph-intercept/main/docs/scan.png" />

- **Activity:** how often it was queried and over what window, the share blocked, when it was last seen, and, for answered queries, the upstream server, reply time, and CNAME.
- **Devices:** which devices asked.
- **Blocked by / Allowed by:** matching lists and your own rules, including blocks through a CNAME.

Technitium doesn't report which block list matched; Blocky reports its denylist group and searches the newest 4 MB of its log; TelltaleDNS names the list and the kind of rule, over the last 7 days. In 2-player mode the panel names the ship's ad-blocker. Scans only read. Close one with the ×, Esc, or a click elsewhere.

---

## The ship

The ship targets and destroys blocked entities autonomously. At five on-screen threats a support drone launches and flanks; at ten a second drone deploys. Drones are recalled when the threat count drops.

Eight ships are selectable from the HUD: **Protector** (NSEA Protector, default), **Falcon** (Millennium Falcon), **Swordfish** (Swordfish II), **Arwing** (Star Fox 64, drawn by Andrew Sprague), **Enterprise** (NCC-1701), **Serenity** (Firefly), **Normandy** (Mass Effect), and **PES** (Planet Express Ship). Switching ships triggers a warp-out/warp-in transition that pushes nearby entities aside.

<img width="476" alt="Ship selector, with eight ships, MISSINGNO., and the hangar" src="https://raw.githubusercontent.com/m00grin/ph-intercept/main/docs/ships.png" />

### The hangar

**HANGAR**, at the bottom of the ship selector, is where you draw your own. Paint it dot by dot, add guns and engines, give it a name and a few lines to say, then hit **FLY IT**. You can also start from a copy of any ship you've drawn, or move one between servers with **EXPORT** and **IMPORT** (under **MORE**).

Ships are saved on the server, up to 12, so every screen that opens ph-intercept can fly them. They live in the `data` volume (`/app/data/hangar.json`), so back that up if you'd miss them. Deleting one is for good as far as the page goes, so **EXPORT** anything you'd miss first.

No `data` volume, as in the CasaOS app, new installs from the Unraid template, and compose files from before 1.4? The hangar still works, but your ships stay in the browser you drew them in. The same goes with `READ_ONLY` on: visitors can fly the server's ships and draw their own, but never add, change, or delete one on the server.

### Gunner mode

Fly the ship yourself. Turn it on in the settings menu; it's off by default, and it isn't on phones and tablets yet.

- **Controls:** the arrow keys or W, A, S, and D to move, and hold Space to fire. On a touchscreen laptop you can also drag. Shots bend a little toward a near miss.
- **Charge:** your hits charge the gun, and the bars at the top show how far you are. Each level adds a bigger shot to the mix (double, beam, then seekers), and the bigger ones come up more often as you level. An enemy that gets past you, or that you fly into, costs five hits of charge.
- **Streaks:** at 10, 25, and 50 hits in a row without a miss, the ship's computer calls it out and you get one, two, or three satellites. Each one saves your streak from a miss or a crash. With none left, a miss ends the streak.
- **The beam:** on a streak, a faint beam shows where your next shot goes. It reaches further as you go, and at 50 it locks on and every shot also takes the enemies marked next to your target.
- **Taking a break:** if enemies are on screen and you do nothing for 10 seconds, or while a scan or a window is open, the ship defends on its own and your gun keeps its power. In a quiet stretch the engines die down until the next enemy shows up.

With sound on, you hear the engine as you fly, and if you keep firing, the gun slowly starts to play a melody. In 2-player mode you fly the left ship.

---

## Sound

Off until you turn it on, under **Settings** in the settings menu. Everything you hear is made live from your DNS traffic, on models of three old sound chips. Pick a mood: **Nebula** (PlayStation), **Deep space** (PlayStation 2), or **Crystal** (Nintendo 64). You can mute the baddies, the friendlies, or the effects on their own.

Browsers keep a page quiet until you've clicked, tapped, or pressed a key on it, so after a reload it may say **TAP TO START**. Nothing is downloaded for sound until you turn it on.

---

## The HUD

A strip across the bottom, divided into four panels:

**INTERCEPT:** blocking status and toggle. Click for timed disables (your ad-blocker's own choices) or a full disable. TelltaleDNS has no full disable: its longest pause is 1 day. A timed disable shows a countdown that survives navigation and syncs if blocking changes elsewhere.

**STATS:** total queries, blocked, allowed, and block percentage. Technitium says **no error** for allowed.

**Lists:** block list size, named the way your ad-blocker names it: GRAVITY (Pi-hole), BLOCKLIST (AdGuard Home), BLOCK LIST (Technitium), DENYLIST (Blocky), or LISTS (TelltaleDNS). A mixed pair reads LISTS. The arrow triggers a list update and confirms when done.

**SHIP:** active ship name. Click to open the ship selector.

<img width="100%" alt="HUD strip: intercept, stats, gravity, ship" src="https://raw.githubusercontent.com/m00grin/ph-intercept/main/docs/hud.png" />

A hamburger button at the left edge of the HUD opens the **Settings** panel, which includes:

- **Friendlies**, **Client**, **Domain**: show or hide friendlies and the client and domain labels
- **CRT filter**: a scanline overlay
- **Auto-hide**: slides the HUD away until you hover it
- **Gunner mode**: [fly the ship yourself](#gunner-mode), off by default
- **Background**: switch style and sky region live
- **Read time**: three levels. Higher ones keep ships and their labels on screen longer and rest your ship lower, to make room. A busy network eases back toward the first level, so the screen doesn't fill up
- **Settings**: sound, 2-player mode, and `ADMIN_KEY`
- **Pi-hole** (or your ad-blocker's name): opens its web interface, one per player

Display settings are saved in your browser.

---

## The background

Four modes are available via `BG_MODE`:

**`starfield` (default):** A real section of the night sky from a star catalog (~12,200 stars to magnitude 6.8, color-coded by spectral type), each at its true position. `SKY_PRESET` picks the region.

<img width="800" alt="Starfield background (Orion preset)" src="https://raw.githubusercontent.com/m00grin/ph-intercept/main/docs/starfield.png" />

Star data is from the **HYG Database** by David Nash ([astronexus.com](https://astronexus.com)), combining Hipparcos (ESA) and the Yale Bright Star Catalogue, and is licensed under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).

**Planets:** Mars, Jupiter, Saturn (with ring), and the Moon are computed from real orbital elements and appear at their actual sky positions, updated hourly.

**Transients:** occasional satellite passes and meteors, including the ISS.

**`nebula`:** A procedurally generated nebula: color lobes, dust lanes, and a synthetic star layer, GPU-rendered.

**`outrun`:** A retro synthwave scene: a banded sun setting over a scrolling neon grid under the stars. Pairs well with the CRT filter.

<img width="49%" alt="The Nebula background, with the Serenity ship" src="https://raw.githubusercontent.com/m00grin/ph-intercept/main/docs/bg-nebula.jpg" /> <img width="49%" alt="The Outrun background, with the Planet Express Ship" src="https://raw.githubusercontent.com/m00grin/ph-intercept/main/docs/bg-outrun.jpg" />

**`dark`:** Plain black, with no rendering overhead.

**`BG_IMAGE`:** A custom image (URL or a `/bg/your-file.jpg` mounted into the container).

These settings are the **default**. Anyone can switch live from **Background** in the settings menu (sky presets too, and **CUSTOM** when `BG_IMAGE` is set); the choice is saved per browser and changes no one else's.

<a id="portainer-note-for-bg"></a>**Portainer:** drop image files into `/data/compose/<stack-id>/bg/` on the Portainer host (where the `./bg` bind mount resolves).

---

[Back to the README](../README.md) · [All docs](README.md)
