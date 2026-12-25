# RoomMind features in detail

The [README](../README.md) gives the overview. This page explains what each feature does and where its limits are. Device types, setpoint modes, idle behaviour and the `Priority` slider are covered in the [Control and Device Guide](control-and-devices.md).

## Control

### Self-learning model and predictive control

Per-room thermal model (Extended Kalman Filter) that learns your home's heating/cooling behavior over time. Automatic fallback to on/off control while learning. Rooms with a temperature sensor of their own get the full benefit, see [Full Control vs. Managed Mode](../README.md#full-control-vs-managed-mode).

### Pre-heating and pre-cooling

Before a warmer schedule block the room starts heating early enough to be warm when the block begins; rooms with an AC likewise start cooling before a cooler block. The lead is limited by the `Priority` slider in the settings and can be switched off per room ("Pre-heat before schedule blocks"). A schedule block can switch it on or off or limit its lead, in the schedule editor or with `preheat` in its data, see [Per schedule block](control-and-devices.md#per-schedule-block). The room page and the room card show a running pre-heat with its target and start.

### Residual heat of radiators

Radiator rooms learn how much heat is still released after heating stops and how long it lasts, and stop early enough not to overshoot.

### Power sensors (device heat)

Devices running in a room heat it: a PC with 300 W warms a small office about as much as a weak radiator. Assign their power sensors to the room in the room's sensors (Device power: sensor entities with device class `power`, in W or kW).

- **Learned per sensor:** a power reading does not say how much of it stays in the room. A PC or a server turns all of it into room heat, a dishwasher or washing machine sends most of it down the drain, an oven gives it off much later. So RoomMind learns for each sensor how much its device warms the room when it draws more than usual (°C/h per kW), from how the temperature follows while the room is not heating.
- **Used only when it helps:** a sensor counts once it measurably improves the room's prediction (at least 40 half-hour windows, a gain clearly above zero and at least 10 % less prediction error). Until then it shows "learning", a sensor that does not help shows "no effect" and is ignored. The status is shown next to each sensor and in the "Device heat" tile of the analytics model card.
- **Constant loads:** a fridge or a server that always draws about the same never leaves its usual load, so it is never used and changes nothing: its heat stays in the room's model as without a sensor, and the heating rate keeps learning.
- **Planning:** the heat of the sensors in use goes into the model as a known input, so it is not booked on the room's heat loss or heating power. The MPC heats less while they run; nothing says when a device switches off, so the plan lets their heat fade over about an hour. The analytics backtest replays it too.
- **No change without sensors:** rooms without power sensors keep their model exactly as before; nothing about power sensors is stored for them.
- **Not counted:** the power of the room's own heaters and ACs. Their heat is already learned as heating power, so a sensor on the same device is ignored with a warning in the log.
- **Readings:** negative readings (a meter that also counts feed-in) count as 0. A sensor without a reading pauses the learning and adds no heat.

### Proportional valve control

TRVs receive calculated setpoints instead of simple on/off, producing smoother temperature curves with less overshoot.

### Direct valve control

TRVs that expose their valve opening as `number` entities (e.g. SONOFF TRVZB) are held at the opening the room needs instead of switching between fully open and closed: fewer valve movements, quieter and steadier heat.

### Solar gain

Estimates solar irradiance from sun position and weather data. The model learns each room's solar response and reduces unnecessary heating.

Optionally, a room gets its own sun sensor (irradiance in W/m², illuminance in lx or a percentage, inside behind the window or outside). RoomMind learns the sensor's scale over the first two days with sun and uses the weather data until then. Afterwards the reading is the room's solar gain, and RoomMind learns from it when the sun reaches the room (orientation, trees, neighbouring buildings) for its forecasts and the covers. A sensor behind a cover is recognized, so the shading is not counted twice. Without a reading the room falls back to the weather data.

## Schedules and targets

### Schedules

Create and edit schedules right in RoomMind: on a week grid on a computer, as a list of days on a phone. They stay normal Home Assistant schedule helpers, and the Schedules tab lists every helper with the rooms that use it. Every block can carry its own heating and cooling temperature, cover schedules a position. Multiple `schedule.*` entities per room with selector switching via `input_boolean` or `input_number`.

### Separate heat/cool targets

Independent comfort and eco temperatures for heating and cooling in auto mode, creating a natural dead-band.

### Manual override

Boost, eco, or custom temperature with configurable duration and instant UI feedback. How long a temperature set on the room climate entity holds (until the next schedule change, a fixed time or until changed back) is set per room, see [Room climate entity](../README.md#room-climate-entity). Automations set an override with its own end (a duration, a point in time or the next schedule change) through the `roommind.set_override` action.

### Changes made on the device

Per room, optional (in the schedule settings). A temperature set on the TRV dial or the AC remote becomes the room target for the room's override duration (by default until the next schedule change), instead of being replaced by RoomMind. An AC switched off on the device, in its app or in Home Assistant keeps the room off for the same time, as long as no other device of the room is on (a thermostat in heat mode counts as on); switching it on again ends that. A device's lowest or highest setting is not taken over (some devices jump there by themselves). Needs devices that report their setpoint to Home Assistant; leave it off for devices that run their own schedule or are changed by automations, since RoomMind cannot tell those changes from a hand on the dial.

### Presence

Link `person.*`, `device_tracker.*`, `binary_sensor.*`, or `input_boolean.*` entities globally or per room. When all assigned persons are away, a room goes to its eco temperature, switches its devices off, or uses its own away temperature, as set under presence. The away temperature is set per room next to comfort and eco and follows eco until you set it. It never asks for more heating or cooling than the schedule does at that moment: leaving during an 18 °C night with an away temperature of 19 °C keeps 18 °C. Rooms can opt out of presence detection to always follow their schedule. What happens to a temporary temperature when everyone leaves is a global choice: it keeps applying (default), it pauses while nobody is home, or it ends once the house has been empty for 10 minutes. "End" only ends a temperature that was set while someone was home or that saw someone come home, so one set from away to pre-heat survives; coming home never ends it. An unknown or unavailable tracker counts as home.

### Eco when the room is empty

Per room, optional. Occupancy sensors (motion, presence) always help the thermal model learn how much heat people and devices add. With "Eco when the room is empty" turned on, they also control the room: once every occupancy sensor has reported the room empty for the delay (default 15 minutes), the room drops to its eco temperature, and it returns to its schedule as soon as someone is detected again. An empty room never gets a higher target than its schedule, and "off" stays off. An empty room is kept at eco and only heats to comfort once someone is in it, so a slow heating system may need an eco temperature close to comfort. An unavailable or missing sensor counts as occupied, and after a Home Assistant restart the delay starts over.

### Vacation

Global setback temperature with end date for all rooms.

## Devices

### Heat source selection

Rooms with both TRVs and ACs automatically route heating demand to the most efficient device based on temperature gap and outdoor conditions.

### One device for several rooms

A device that serves several rooms, such as a furnace, a central air conditioner or underfloor heating with one thermostat, is set up once: Settings > **Devices for several rooms** > Add, pick the device and its rooms. On a new installation the dashboard asks for it too. Every room keeps its own sensor, targets and schedule. RoomMind decides once for the device: it runs as long as the coldest room is further off its target than another room is too warm (the other way round when cooling), so without dampers the rooms share the difference. A room with an open window, without a sensor reading or with climate control off does not count. The room card names the room the device runs for, or the one it waits for. A tap on the device, in the settings, on the dashboard or in one of its rooms, opens the same page: what it is doing, its rooms and its settings.

- **Dampers** (optional, per room): motorized dampers or smart vents in the air ducts, as `cover`, `switch` or `input_boolean` entities. They close while a room has enough and open when it needs the device. **Rooms to keep open** is the share of the rooms that always stays open while the device runs, so it gets enough air.
- **Even out the rooms with the fan** (optional): while the device neither heats nor cools, its fan alone moves air between the rooms when that helps a room that is off its target. It stays off at night while a room is on eco.

More in the [control and device guide](control-and-devices.md#one-device-for-several-rooms).

### Cooling only

A room heated by a furnace or radiators that also has its own air conditioner: switch on **Cooling only** in the air conditioner's settings and it never heats, the other devices do that. The switch belongs to the device, so it applies in every room that has it.

### Boiler or outdoor unit behind the room devices (compressor groups)

Settings > Devices for several rooms > Add > Boiler or outdoor unit. Define groups of climate devices sharing a boiler or an outdoor compressor. The boiler or outdoor unit (gas boiler, heat pump outdoor unit, main switch of a central air conditioner), called main device here, is switched on as soon as a room in the group wants to heat or cool, and off when all rooms are idle. The main device can be a thermostat (`climate`, it gets heat, cool or off) or a `switch` / `input_boolean` (turned on and off). Per group you can also set:

- **Rooms needed:** the main device runs only while at least this many rooms of the group want to heat (or cool). A single room then opens its own valve but does not start the boiler alone, and its model learns that time as a room without heat. Never more than the group's rooms with climate control on. Rooms needed and the delays apply to cooling too.
- **Start delay and run-on** (seconds): demand must hold for the start delay before the main device switches on, and it keeps running for the run-on after demand drops. Demand that drops or returns within the wait switches nothing. Both run to the second, alongside the minimum run and off times (whichever ends later).
- **Setpoint of the thermostat:** `Do not set` only switches its mode. `Fixed value` sends the same setpoint for every run (e.g. a boiler's flow temperature). `From the rooms` is for a room thermostat that runs the boiler: its setpoint follows the room furthest from its target, so a boiler that can adjust its power runs longer at a lower level instead of starting often. If that thermostat is also a device of a room, the room counts like the others.
- **On and off temperature** (with `Fixed value`): the setpoint it gets when heating and when switched off, kept within the thermostat's own range. The off temperature needs an on temperature. A thermostat that can also cool keeps its heat mode only after it last heated, otherwise it is switched off; after cooling it gets no off temperature. `When switching off` decides whether it is switched off or keeps its heat mode at the off temperature. A thermostat switched by hand is set back on the next cycle.

Enforces minimum run and off times to prevent short-cycling. Until `min_run_minutes` has elapsed, a device keeps its last active setpoint, including a boost setpoint, so the room can overshoot its target further than without protection. A target that changes on purpose in the meantime (override, vacation, schedule off, presence) is passed on to the device right away (a device with a single heat/cool setpoint only when that cannot push the room the wrong way).

RoomMind's own minimum run is 10 minutes. A group with `min_run_minutes` of 5 or less shortens it to 5 minutes for heating runs the room's ACs carry alone (no TRVs heating along). Every AC of the room must be in such a group. This suits a single-stage furnace behind an AC-type thermostat, which heats at full power whatever the setpoint and overheated small zones in 10-minute runs. Cooling keeps 10 minutes: shorter cooling runs only pull the air down, and the room warms back past the target. Radiator and underfloor heating keep their own minimum run.

### Idle modes

AC and heat pump devices can switch to fan-only or setback mode instead of turning off, keeping air circulation or low-load operation active. TRVs can stay on at a setback too. The setback distance is set per device (empty = 2 °C, or 0 °C for a Direct TRV with a room sensor, which then holds the target itself). Optionally, setback turns the device off after a long pause with no demand ahead. A device that does not take its setback (for example an AC whose real minimum in heat mode is above the one it reports) gets the closest value it takes, or is turned off when none short of the target works.

### Setpoint mode per device

Choose proportional (boost setpoint) or direct (exact target) control per device for optimal results with different hardware. For direct devices whose internal sensor reads differently from your room sensor, a setpoint offset shifts the temperature sent to the device.

### Climate control per room

Disable climate control for individual rooms while keeping other rooms active.

### Valve protection

Periodic cycling of idle TRV valves to prevent seizing and calcification.

## Around the room

### Windows and doors

Pauses climate control when windows or doors are open, with configurable open/close delays.

After a restart, RoomMind waits until the window sensors report a state (at most 5 minutes; a sensor that is still unavailable then counts as closed). A sensor that no longer exists at all (deleted or renamed) counts as closed right away once Home Assistant has finished starting, with a warning in the log. A sensor that drops out briefly keeps its last state.

### Covers and blinds

Smart cover deployment based on predicted solar overheating. Includes night close, manual override detection, cover schedules, and an optional per-room hold that keeps covers up while a window is open (checked every 30 s, a cover already moving is not stopped).

### Mold risk

Surface humidity estimation using the DIN 4108-2 method. Configurable notifications and automatic temperature raise to prevent mold growth. Each room can switch mold protection off or use its own prevention intensity (sensor settings of the room, humidity section).

### Air quality (CO₂/VOC)

Per room, optional. Add a CO₂ and/or VOC sensor in the room's sensor settings. From the threshold on (CO₂: 1000 ppm by default, the level from which the German Environment Agency asks for more fresh air) the room page and its tile on the RoomMind dashboard show a hint and `binary_sensor.roommind_{area_id}_air_quality` turns on; it turns off again below 80 % of the threshold (800 ppm). VOC sensors report an index, ppb or µg/m³, so the VOC threshold is entered in the sensor's own unit; without one the reading is only shown. Optionally pick a ventilation entity (`fan.*`, `switch.*` or `input_boolean.*`, e.g. an extractor fan or the boost of a ventilation unit): RoomMind switches it on when the air turns bad and off again once it is good, after at least 15 minutes. It only switches off what it switched on itself, leaves a fan alone that someone switched off during a bad spell, switches nothing on while climate control is off and switches its own fan off then. An AC's fan mode only recirculates the air and does not lower the CO₂, so RoomMind does not use it for this.

### Device batteries

Nothing to set up. RoomMind finds the battery of every thermostat and AC in a room through its device: a battery sensor in %, a battery binary sensor, or a `battery`/`battery_level`/`battery_low` attribute on the climate entity when the device has no battery entity. At 15 % or less (or a low-battery flag) the room page and its tile show "Battery low", at 5 % or less "Battery empty", and a battery device that has been unavailable for over an hour shows "Battery empty?". The low hint stays until the battery is back above 25 %. Optionally, the notifications settings send one message per device when it turns low or empty (to the same recipients as mold messages), with a reminder after a week (low) or a day (empty). While all devices of a room are unavailable, the model does not learn, because the heating it would learn from cannot be known.

### Electricity price

Optional. Pick a price source (Tibber, Nordpool, EPEX Spot, aWATTar, ENTSO-e, Octopus, a template, or a switch that is on during PV surplus or off-peak) and let chosen rooms move their schedule target by up to 2 °C: a little warmer while it is cheap before expensive hours, a little cooler while it is expensive (cooling the other way round). Overrides, vacation and absence are never shifted. Rooms with radiators on gas next to an AC can also pick the heat source by price. The analytics page shows the price and how many heating hours fell into cheap and expensive times.

### Outdoor areas

Mark rooms as outdoor (e.g. balcony) to disable climate control while keeping monitoring.

## Analytics

![Analytics](images/analytics.png)

Select a room and time range (24h / 7d / 30d / 90d / custom) to view temperature and humidity history, heating/cooling power, solar irradiance, and model predictions. Export as CSV or diagnostics report.

- **This period**: time on target (within 0.5° of the wanted band, open windows left out), too cold/too warm shares, mean deviation, heating and cooling hours with the number of runs, and window-open hours.
- **Daily rhythm**: an overview of at least 14 days by hour, with the selected range marked. It stays on the latest days, grows with a longer range (up to 31 days) and moves back for an older one. One view shows when the room heats or cools and when windows were open, the other when it missed its target. Hover or tap an hour for its figures, tap a day to show it in the chart above.
- **Heat loss** in the model card: how many degrees per hour the room loses without heating at 10° difference to outside, for comparing rooms or a renovation before and after. Degrees per hour, not watts, because RoomMind does not know the size of the room.

Humidity needs a humidity sensor on the room. Humidity and time on target start with the first readings after the update, older history has neither. Rooms with a CO₂ sensor get a CO₂ plot below the temperature, from the first reading on.
