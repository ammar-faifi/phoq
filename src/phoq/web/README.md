# Virtual lab — 3D visualizer for `phoq`

A browser view of an optics setup that lives in Python (Three.js, no build step). The page does
no physics. It renders the components the Python server reports, lays them out automatically,
streams oscilloscope traces and photon counts, and sends every edit back to the Python objects.

## Run

From the project root:

```bash
phoq serve examples/basic_link.py
```

Then open http://127.0.0.1:8000. The FastAPI server serves this directory as well as the API.
Other setups are in `examples/` (`delay_line.py`, `mzi_interference.py`, `modulated_link.py`,
`mpqkd.py`), or
pass your own script that defines `setup`. To use another server, open the page with
`?api=http://host:port`. Three.js 0.170 loads from the jsDelivr CDN.

## What you can do

| Action | Effect in Python |
| --- | --- |
| Edit a parameter in the Inspector (a number is typed, with or without its unit: `6.25M`) | `setattr(component, name, value)`, validated, then autosaved |
| Drag a fiber connector onto a free port / away from it | `setup.connect(...)` / `setup.disconnect(...)` |
| Pick a channel source in the scope window or Inspector | connects `pd.rf` ↔ `osc.chN` (a generator output can be viewed too) |
| Inspector → Electrical connections on a modulator | plugs an AWG channel into `mod.rf` or a DC-supply output into `mod.bias`; the modulator has no drive of its own |
| Click or drag a toolbox item | adds an instance of that Python class |
| `Del` | `setup.remove(...)` |
| `Space` on a laser | toggles `enabled` |
| AUTOSET / RUN | `Oscilloscope.autoset()` / the `running` parameter |
| Trigger mode in the scope window | the `trigger_mode` parameter: Auto draws a sweep without a trigger too, Normal keeps the last triggered one until the next comes. While the scope waits its screen says WAIT, how much signal it has searched and how far it is behind the lab clock. The sweep on the screen follows the knobs all the same; where H-pos or the time base reaches past its record, the screen stays empty |
| SINGLE | `Oscilloscope.arm()`: the scope waits for the first trigger, shows that one sweep and holds it (RUN resumes) |
| BW / Sample in the scope window | the `bandwidth` and `sample_rate` parameters; the screen's status line shows the effective rate, bandwidth and record length |
| Laptops (top bar) | one tab per laptop — a party's (`--protocol` / `--party`) or the lab PC (`--analysis`) — with its processes' output, status, read-outs and network counters, Stop / Restart (re-imports the script) / Clear; "Load script" attaches another file. Drag the drawer's top edge to resize it (remembered in this browser). Laptops sit on the shelf's lower board and open their tab when clicked |
| Switch and Ethernet cables | the parties' classical channel (TCP on localhost); the switch is visual only, its port LEDs blink when a laptop sends or receives |
| Room temperature controller (shelf) | `RoomTemperatureController`: its screen shows the room's temperature from every report, amber while MOD IN drives it. The lab clock (`setup.clock`) runs with the wall clock, so an AWG on MOD IN drifts the room in real time (a protocol run steps it block by block, by the time taggers' stream or by `--block-period`), sped up by the controller's Time lapse. The inspector's Room time row is that sped-up time. A setup has at most one, so the toolbox greys it out once one is in |
| Export (top bar) | saves a file named after the setup: an image of it (below), its 2D schematic, `phoq.schematic(setup).to_svg()`, `setup.to_python()` or its bill of materials, `phoq.bill_of_materials(setup).to_markdown()`: the parts counted with their specifications, products and datasheets, the electrical connections and what it leaves out |

Moving or rotating parts (`R`) only changes the layout. That is remembered in this browser per
setup, and **Auto layout** re-arranges everything along the light path.

The buttons in the top bar are icons. Rest the pointer on one, or `Tab` to it, for a tooltip with
its name, its key and what it does; when a button is off, the tooltip says why. The Help window
(`H`) lists the icons with their names, also for a touch screen, which has no pointer to rest.

Under the setup's name the top bar shows the server's address, the effective frame rate, the wall
clock (the clock face) and the lab time (the flask), each named in its tooltip. The frame rate is
how many frames of the simulation really arrive per second, averaged over three seconds: 15 at most,
fewer where a frame takes long to compute, and falling to 0 if they stop. Its tooltip adds how often
this page redraws the lab. The wall clock is real time: it counts from 00:00:00 when the server
starts, whether or not a page is open, and runs on however slowly the frames come. The lab time is
the setup's own, `setup.clock`, and its tooltip says where it comes from. Without a protocol it runs
with the wall clock; a protocol run steps it block by block
([docs/README.md](../../../docs/README.md), "The lab clock"). In a narrow window the buttons need
the width, and the address, the frame rate, the wall clock and the lab time go in that order.

The **Inspector** button in the top bar (or `I`) hides the inspector, and the 3D view takes its
width. Unlike the toolbox it never opens or closes by itself: it stays as you set it, also after
a reload, until you press the button again.

The **Optical table** button in the top bar picks the table's size, which its tooltip shows:
presets from a 0.9 × 0.6 m breadboard to a 4.8 × 1.8 m (16′ × 6′) table, or any custom width ×
depth from 600 × 450 mm to 5000 × 2000 mm. By default the parts are re-arranged to use the new
space. Untick that to keep them where they are; anything that no longer fits is pulled back onto
the table. **Fit to setup** sizes the table to the current layout, in 5 cm steps, with the laptops
and the instruments on its shelf in one row each, 4 cm apart. A setup you open for the first time gets
the standard 1.5 × 0.9 m table, or that size where the setup needs more, and each setup
remembers its table. On a narrower table the shelf's instruments move closer together, down to
1 cm apart; instruments and laptops that still don't fit go on boards added above, the laptops'
below the instruments'. The table size is a view setting only; the Python setup doesn't change.

The **2D** button shows the setup as a schematic in place of the 3D scene, the one that
**Export → Schematic** saves, in the lab's colors. It follows the setup as it changes. Click a
part or a fiber to select it: the inspector, `Del` and `Space` work as in 3D. Drag to pan, and
use the wheel to zoom; **Reset view** shows all of it again. The view stays as you set it, also
after a reload. **Light flow**, **Optical table** and **Auto layout** only change the 3D scene, so
they are off in the meantime. The server draws the schematic, with a frame for each party it
runs; [docs/README.md](../../../docs/README.md#schematic) explains its layout and symbols.

**Export → Image** saves a PNG for a figure: the setup alone in the default view, its parts
with their cords, cables, instruments and laptops, and each party's name below its station when
the parties have tables of their own, but no table, shelf, floor or background. It is
transparent around the setup and trimmed to it with a small margin, 3000 pixels on its longer
side (300 dpi at 25 cm). The frame is always that of a 16:9 window, so neither the window nor
the camera nor a selection changes it. The light flow is drawn as in the view; with **Light
flow** off, the cords are plain yellow. The browser draws the image, so `phoq export` has no
such format.

A lab running parties (`--protocol`, `--party`) gets a table per party, side by side in the
order `PARTIES` declares them; an eavesdropper loaded with `--party` goes between the stations
whose link she taps. A station's table holds the parts its `instruments` tuple names; any other
part goes with the station whose named part is nearest along the cords and cables (a fiber spool
goes with the station that feeds it). The station's instruments and laptop sit on that table's
shelf, and a plate on the front of the table shows the party's name. The table button then sizes
every table alike. Auto layout mirrors a station whose light leaves toward the left, its parts
turned round so that its output faces the table it feeds. Untick **A table for each party** in
the table menu to put all stations on one table. Each arrangement keeps its own table size and
layout, and each setup remembers which one you chose.

If the server stops, the page shows the start command and reconnects on its own.

## Files

```
index.html          layout, import map
style.css           dark theme
js/main.js          Lab: mirrors server state into the scene, routes commands
js/api.js           REST + WebSocket client
js/parts.js         3D models per Python type (generic fallback) and coax cables
js/fiber.js         patch-cord visuals: draggable connectors, light flow, open-end glow
js/layout.js        automatic placement, a table per party or one for all, the shelves
js/scope.js         scope display (also the 3D screen texture) and scope window
js/interaction.js   picking, dragging, port snapping, keyboard, toolbox drops
js/ui.js            toolbox, generated inspector, table and Export menus, warnings, toasts, help
js/numfield.js      number boxes: typed values with units, ▾ common values, limits refused
js/tooltip.js       the top bar's tooltips: each icon's name, key and what it does, each read-out
js/schematic.js     the 2D view: the server's schematic, panned, zoomed and selected in
js/scene.js         renderer, camera, lights, tables, shelves, the image export
js/textures.js      procedural canvas textures
js/util.js          formatting helpers
walkthroughs/       animated walkthroughs of setup.run() through the engine, of the spectrum
                    analyzer, oscilloscope and photon counter code, of a station folding its
                    time stamps and of Bob recovering Alice's clock, linked from the Help (?)
                    window; built by
                    tools/walkthroughs/build.py, do not edit by hand
```
