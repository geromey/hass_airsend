# Intermediate position of Profalux covers

[Back to the README](../README.md)

Profalux motors can store an intermediate position, also called favorite. The
official integration only sends up, stop and down. This fork adds the command that
recalls this position.

Every Profalux cover (channel `id: 25455`) automatically gets an **Intermediate
position** button, without any option. It sends the cover to the position stored
in its motor. It uses the same radio channel as the cover, always through the
local connection.

## In the cover details

The cover details dialog automatically provides a three-position slider.
Drag the handle and release it when the desired command appears. The top
quarter selects **Open**, the middle half selects **Favorite** and the bottom
quarter selects **Close**. Crossing the middle during a drag sends no command.
You can also tap the drawing or use the arrow keys.

The first row shows **Open**, **Favorite** and **Close** with the same icons
as io-homecontrol shutters. **Stop** spans the row below. **Favorite** uses the
icon of the 50% level and recalls the position stored in the motor. That position can
be at any height.

Profalux motors do not report position. The highlighted button and the slider
follow the last command sent through this integration, including commands sent
from another dashboard. After **Stop**, no position is highlighted. A separate
remote can move the cover without updating Home Assistant.

The extra controls use the Home Assistant 2026.12 cover dialog layout.
If a frontend update changes the layout, the separate **Intermediate
position** button remains available.

## Optional: show it on the same line as the cover

Home Assistant shows the button on its own line. The integration also provides a
row that puts it before the standard controls. There is no file to copy and no resource to add:
use the row in an **Entities** card.

```yaml
type: entities
entities:
  - type: custom:airsend-cover-row
    entity: cover.bedroom
```

The row shows **Favorite** first, followed by **Open**, **Stop** and **Close**.
The last three controls line up with rows that have no preset. The icons match
the dialog, including the square for **Stop**.
The row highlights the last commanded preset in the theme's primary color.
After **Stop**, all three icons return to their normal color.

The button of the same cover is found automatically. `intermediate` selects
another button and `intermediate_name` changes the text shown on hover. For a
two-way [roof window](two-way-io.md#roof-windows), the row shows its Ventilation
button instead.

## What it does to your devices

* The button sends `USERPOSITION` through the **official addon**, on the radio
  channel that the cover already uses. There is no pairing, no key and no direct
  link with the box.
* This command is never sent through airsend.cloud, which would turn it into
  another command. It therefore needs a `spurl`, and an error is shown if it was
  not sent.
* It only **recalls** the position. To change it, follow the instructions of the
  motor.
* Profalux is one-way: Home Assistant knows what it sent, never where the cover is.
* The integration loads one script, [`airsend-cover-row.js`](../custom_components/airsend/www/airsend-cover-row.js),
  in every dashboard. It defines the row above and changes the details dialog of
  Profalux covers and two-way roof windows only. Home Assistant has no official extension point for this
  dialog, so an update can break the slider. The script sends nothing outside Home
  Assistant.
