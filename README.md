![Your printer, your network, no cloud: a mountain being printed layer by layer](docs/images/banner.webp)

# Anycubic 3D Printer - Local Control - NO Cloud

**Other integrations make you say "OK". This one makes you say WOW.** Live camera, speed,
temperatures, filament, phone alerts and one-tap prints, all in Home Assistant. No account. No
rooting. Still running when the internet is not.

[![hacs](https://img.shields.io/badge/HACS-Default-41BDF5.svg)](https://hacs.xyz)
[![Open your Home Assistant instance and add this repository to HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=chrisfore&repository=anycubic_ha_local&category=integration)
[![Stars](https://img.shields.io/github/stars/chrisfore/anycubic_ha_local?style=flat&color=f5c518&label=stars)](https://github.com/chrisfore/anycubic_ha_local/stargazers)
[![Buy me a beer](https://img.shields.io/badge/%F0%9F%8D%BA%20Buy%20me%20a%20beer-GitHub%20Sponsors-f9dc46)](https://github.com/sponsors/chrisfore)
[![Venmo](https://img.shields.io/badge/Venmo-%40Chris--Fore--20-f9dc46)](https://venmo.com/u/Chris-Fore-20)

## Your slicer just got a cockpit

Open the **Device** tab in OrcaSlicer and there is your printer, live. Three looks, one switch. Go
ahead, say it: *wow*.

### Mountain

Every print builds a mountain: Mount Regan, Idaho, layer by layer, exactly as far along as your part.

![The Mountain look: the mountain at 63 percent beside the live camera, print speed, temperatures, buttons and filament](docs/images/look-mountain.webp)

### Dials

Speed on the left. Progress on the right. Your print in the middle. Making vroom noises is optional.

![The Dials look: large gauges for speed and progress on either side of the live camera, three temperature gauges below it](docs/images/look-dials.webp)

### Basic

Is a mountain a bit much before coffee? We heard you. No graphics, nothing moves, every button still
there. We will try not to take it personally.

![The Basic look: a plain light page with a progress bar, the live camera, print speed, temperatures, buttons and filament](docs/images/look-basic.webp)

## And one for your dashboard

The same cockpit is now a Home Assistant card. Your wall tablet will feel underdressed. Edit a
dashboard, press **Add card**, pick **Anycubic Printer**. Nothing else to install. On your phone,
on your tablet, on the couch: all three looks, plus nozzle, bed and fan settings.

![The card on a phone in its three looks: Mountain, Dials and Basic](docs/images/card.webp)

## Your printer. Your data. Your house.

Cloud "controls" send your printer's business through somebody else's servers, so you can press
*Pause* on a machine ten feet away. Why give your data away for that, when you can do the same
right here and keep everything you own on your own network?

- **Your camera** stays yours. Nobody else needs to watch you print a fourth benchy.
- **Your files** go from you to your printer. No layover.
- **Your buttons** work when the internet is down, and when somebody else's server is.

## Go ahead, copy us

Seriously. The code is open, and we have helped others get their own Anycubic projects going,
because a better community is better for everybody. Use it, learn from it, build on it. The license
only asks that you share it the way we did.

You can copy the code. The *wow* you will have to bring yourself. We are the leader for Anycubic in
Home Assistant, and we plan to keep it that way.

## What you get

| | |
| --- | --- |
| **LIVE CAMERA** | Watch from anywhere in Home Assistant. Click it in the slicer to go big. |
| **REAL CONTROL** | Pause, resume, stop, speed, temperatures, fans, light. |
| **DASHBOARD CARD** | The whole printer in one card. It comes with the integration. |
| **EVERY SPOOL** | ACE colors, materials, amount left and humidity. Add dryer time while it runs. |
| **PHONE ALERTS** | Know that it stopped, and why: "Filament is stuck". |
| **PRINT FROM YOUR PHONE** | Pick a file, press go. *Kobra S1 and S1 Max.* |
| **COOLS ITSELF DOWN** | You are told when the part is ready to take off. *Kobra S1 Max.* |
| **NO PURGE LINE** | Nothing to scrape off the bed. *Kobra S1 and S1 Max.* |

**Works with** Kobra S1 · S1 Max · Kobra 3 · 3 V2 · 3 Max · Kobra 4 · Kobra X · ACE · ACE 2

## Go

1. On the printer: *Settings → Network →* **LAN Mode** on.
2. In HACS: download this, then restart Home Assistant.
3. *Settings → Devices & Services → Add Integration →* **Anycubic**, and enter the printer's IP address.

Done. Everything else shows up on its own. That was the hard part.

## Want the details?

**[Read the full guide on GitHub](docs/GUIDE.md)**: every setting, every entity, and what to do when something is off.

- [Add the dashboard card](docs/GUIDE.md#dashboard-card)
- [Set up the page in OrcaSlicer](docs/GUIDE.md#print-from-a-slicer)
- [Print from Home Assistant](docs/GUIDE.md#print-from-home-assistant)
- [Supported printers](docs/GUIDE.md#supported-printers)
- [Phone notifications](docs/GUIDE.md#print-events-and-notifications)
- [Troubleshooting](docs/GUIDE.md#troubleshooting)

Found a bug, have an idea, or want your printer added?
[Open an issue](https://github.com/chrisfore/anycubic_ha_local/issues/new/choose).

⭐ **Did you say wow? Star the repo.** It is how other Anycubic owners find it.

## License

Copyright (c) 2026 Chris Fore and contributors.

From v1.2.20 on, this integration is licensed under the GNU Affero General Public License v3.0 or
later. See [LICENSE](LICENSE).

The page in OrcaSlicer's **Device** tab and the dashboard card use the Barlow Condensed font (Copyright 2017 The Barlow
Project Authors, [SIL Open Font License](custom_components/anycubic/page_assets/OFL.txt)). Its
mountain is Mount Regan in Idaho; terrain data courtesy of the U.S. Geological Survey.
