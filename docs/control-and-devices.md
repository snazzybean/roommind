# Control And Device Guide

This page explains RoomMind's control settings and related device options.

## What Priority Does

In `Settings -> Control -> Priority`, the slider balances comfort against runtime/energy use for predictive control.

- Toward `Comfort`: RoomMind reacts earlier and works harder to stay close to the target temperature.
- Toward `Efficiency`: RoomMind allows more drift around the target to reduce heating/cooling runtime.

### Pre-heating

When a schedule block raises the target (for example eco 17 °C until 06:00, then 21 °C), RoomMind works out from the learned room model how long the room needs to heat up and starts early enough for the room to be warm when the block begins. Rooms whose radiators need hours to recover from a night setback start correspondingly early.

- At the default position and toward `Comfort`, pre-heating may start up to 12 hours ahead.
- Below the default, the longest pre-heat lead shrinks with the slider (for rooms and blocks without a maximum lead of their own in minutes); at full `Efficiency` RoomMind only heats shortly before the block, as before v1.7.9. The room then reaches the comfort temperature some time after the block has started, which uses a little less energy. The line under the slider shows the current limit in hours.
- Each room has its own switch `Pre-heat before schedule blocks` in the schedule section. Turned off, that room does not heat for a warmer block before it begins, whatever the slider says, for example a bedroom that should not heat up during the night. It still holds the lower temperature until then and reaches the comfort temperature some time after the block has started. The same applies to the end of a vacation or an override. The switch is shown for rooms with their own temperature sensor in `Intelligent (MPC)` mode; underfloor heating keeps its own pre-heating unless an orchestrated AC heats the room.
- While the switch is on, the row `Maximum lead` below it limits how early the room may start: `No limit` (the default) or `Limited` to a number of minutes, from 5 minutes to 12 hours, for example a room that should never start more than an hour ahead. Minutes set here apply as set, also beyond the slider's limit; the slider only caps a lead without a limit, and the dialog says how far it allows. Turning the switch off and on again keeps the minutes.
- Underfloor heating uses its own pre-heating that accounts for the heat stored in the screed.
- Radiator rooms learn how much heat their radiators release after a run stops, and how slowly (from the room sensor in the hour after each undisturbed run). A run whose stored heat carries the room to the target stops early, also during pre-heating. Where a short run is enough, the pre-heat is a short run started as late as it still reaches the block, so less of the stored heat arrives after the block. Diagnostics show the learned values as `residual_scale` and `residual_decay_minutes`.
- Rooms with an AC that cools pre-cool the same way: when a cooler schedule block (for example comfort 24 °C after eco 27 °C) cannot be reached by starting shortly before it, cooling starts early enough that the room is near the target when the block begins. It counts on the AC pulling the air down quickly at the start of a run, as the learned model does. The slider limit, the room switch and its maximum lead apply to pre-cooling too; the switch is then called `Pre-cool before schedule blocks` (cool only) or `Pre-heat and pre-cool before schedule blocks`.
- `Simple` control mode does not pre-heat or pre-cool.

#### Per schedule block

A schedule block can differ from the room's switch. In RoomMind's schedule editor, open the block and pick under **Pre-heating**: `Like the room`, `No limit`, `Limited` (with the minutes) or `Off`. The editor stores it as `preheat` in the block's data, next to `temperature`, which can also be set by hand in Home Assistant's schedule helper:

```yaml
- from: "06:00:00"
  to: "08:00:00"
  data:
    temperature: 22
    preheat: 45     # at most 45 minutes ahead
- from: "17:00:00"
  to: "22:00:00"
  data:
    preheat: false  # only once the block begins
```

`true` pre-heats without a limit even in a room whose switch is off, `false` (or `0`) behaves like the switch turned off for this block (heating starts only once the block begins), a number limits the lead to that many minutes (also below 30), longer or shorter than the room's. The same goes for pre-cooling before a cooler block. Without `preheat` (`Like the room`) the room's switch and maximum lead apply. Minutes, on the block or on the room, apply as set; the `Priority` slider caps only a lead without them (`true`, or a room with `No limit`), and the block editor says so. Like the switch, it applies to rooms in `Intelligent (MPC)` mode and not to the screed pre-heating of underfloor heating. The editor shows the choice only when a room using the schedule can start early, and names it after what those rooms do (`Pre-heating`, `Pre-cooling` or both).

This setting does **not** change your schedule targets, overrides, comfort temperature, or eco temperature. It only changes how hard predictive control tries to reach and hold those targets.

## Thermostat vs Climate Device

Both options are Home Assistant `climate.*` entities, but RoomMind treats them differently:

- `Thermostat`: a radiator thermostat / TRV style device.
- `Climate Device`: an AC, heat pump, or other climate entity used for cooling or forced-air heating.

In practice:

- Choose `Thermostat` for radiator valves and similar heating-only valve devices.
- Choose `Climate Device` for ACs, minisplits, heat pumps, and other self-contained HVAC units.

A climate device that can heat heats along with the thermostats in `Auto`. In `Heat only` it stays off when the room also has a thermostat, unless `Smart source selection` is on. In a room with only climate devices, `Heat only` heats with them. An air conditioner set to `Cooling only` never heats, in no mode; use it when a furnace or radiators do the heating and the room may still cool in summer.

## One Device for Several Rooms

A furnace or central air conditioner with one thermostat for the house, or underfloor heating with one thermostat for several rooms, is set up once for all of them, under Settings > `Devices for several rooms` > `Add`. Pick the device and the rooms it serves. If it cannot cool, RoomMind asks what it heats with (air, radiators, floor), because radiators and floors keep giving off heat after a run. The device settings (idle behaviour, setpoint mode, fan) apply to all rooms; only the dampers belong to a single room.

Rooms can be added and taken out there at any time. A room without a device of its own asks whether it hangs on the device as well.

Each room should have its own temperature sensor. A room without one has only the reading of the thermostat, which usually hangs somewhere else.

### How it decides

Every room works out what it wants as if it had the device to itself. RoomMind then decides once:

- The device starts when a room needs it and that room is further off its target than any other room would be too warm (too cold when cooling). It stops when that turns around. The largest deviation in the house stays as small as it can be.
- Without dampers that means a compromise: the coldest room may end up a little below its target, the warmest a little above.
- If one room wants heating and another cooling, the room further off its target decides. The device pauses before it changes over.
- A room with an open window, without a sensor reading or with climate control off does not count. The others go on.
- A temperature you set on the thermostat itself counts for the room it hangs in, if that room [takes over changes made on the device](#changes-made-on-the-device), otherwise for all rooms that do.

The thermostat stops by its own sensor, so RoomMind sends it a setpoint a little past its reading and raises it in small steps only if the device does not start.

### Dampers

Add the motorized dampers or smart vents of a room under `Air dampers of this room` (`cover`, `switch` or `input_boolean`). RoomMind opens them while the room needs the device and closes them once it has enough, so the other rooms can go on.

`Rooms to keep open` is the share of the rooms whose dampers stay open while the device runs. Rooms without a damper count as open. Too little air can overheat a furnace or ice up an air conditioner, so lower it only if your system has a bypass or its manual allows it. A damper that does not move counts with the position it reports, not the one RoomMind asked for.

Dampers taken out of RoomMind are opened first.

### Even out the rooms with the fan

With `Even out the rooms with the fan` the device runs only its fan while it neither heats nor cools, as long as warmer rooms can help a colder one (or the other way round in summer). It only helps where ducts connect the rooms. The fan can be heard and draws power, a furnace blower 300 to 500 W, and it stays off at night while a room is on eco.

Some thermostats, Nest among them, run the fan only while they are not off. Choose `Setback` under `When idle` for those.

## Full Control vs Managed

An external room temperature sensor is the key split:

- `Full Control`: RoomMind uses the external sensor as the room truth and can actively shape device output.
- `Managed`: without an external room sensor, RoomMind sends target temperatures but the device mostly regulates itself using its own internal sensor.

This matters for the options below.

## Changes Made on the Device

RoomMind writes its setpoint to every device it controls and sets it again when the device reports something else, so a turn of the TRV dial is undone with RoomMind's next command (usually within 30 seconds; a TRV that RoomMind switched off keeps the value until its next run). With `Take over changes made on the device` (schedule settings of the room, off by default) such a change becomes the room target instead, until the next change of the active schedule, like a temperature set on the room climate entity. Without a schedule it holds until you end the override; if the schedule helper cannot be read at that moment, for 6 hours. A running override, also one with a duration, is replaced and then holds until the next schedule change as well.

- The value set on the device is the new target, also in `Full Control`, where the device showed RoomMind's boost or idle setpoint before (e.g. 29.5 °C while heating, or 5 °C while idle). A direct setpoint offset is taken off again. Afterwards the device shows RoomMind's setpoint for the new target, not the value turned in.
- ACs count too: a TRV and an AC in heating mode change the heating side, an AC in cooling or dry mode the cooling side, a range change on a `heat_cool` device both sides.
- Only devices that report their setpoint to Home Assistant can be followed. IR devices without state feedback cannot.
- Thermostats always change the heating side. An AC with a single setpoint in `heat_cool`/`auto` changes the side it reports heating or cooling for; when it reports neither, or is off or in fan mode, it counts only in heat-only or cool-only rooms (for the side the room uses). A change on a side the room does not use (e.g. a thermostat in a cool-only room) is ignored.
- RoomMind cannot see who changed a setpoint. A value it sent itself and the device has not shown yet counts as RoomMind's, as does a setpoint the device reports while RoomMind switches its mode (until the device shows that mode and up to a minute after, at most 5 minutes after the command). A mode picked on the device itself does not count as such a switch. Two kinds of values are taken as the device's own and never taken over: a value at the device's lowest or highest setting (some thermostats jump there by themselves; turning the dial all the way down or up is therefore not taken over either), and the value an AC answers with when RoomMind sent one at the edge of its range (an AC that reports up to 35 °C but heats only up to 31 °C answers RoomMind's 34 °C with 31 °C): within 3 minutes of such a send, a value between the previous one and the send counts as the AC's, also when it was set on the remote. Everything else counts as a change on the device, also a device's own weekly program, its frost or window protection setting a setpoint, or an automation writing to the device. Leave the option off for such devices.
- Like every override, the taken-over target outranks vacation, presence and an empty room, and lifts the outdoor temperature limits while it lasts.
- An AC switched off on the device, in its app or in Home Assistant holds the room off for the same time (override "Off"), if afterwards no device of the room is in a mode other than off. A thermostat in heat mode counts as on even while it rests at a low setpoint, so in such a room, and in a room with a second AC that still runs, RoomMind switches the AC back on as before. Switching a device of the room or the room climate entity on again ends the off, and a setpoint turned on a device that counts (see above) replaces it; "Schedule" on the room page or the dashboard card, or the preset `none` on the room climate entity, ends it too. While the room is held off, RoomMind neither dries the coil of its ACs nor wakes one of them for a ducted system. Thermostats switched off are not taken over (many switch off by themselves for window or frost protection). Mold prevention still heats a room held off, as it does with a schedule set to off; RoomMind has no frost protection of its own. With presence set to pause or end a temporary temperature, the off pauses or ends like any other override.
- RoomMind's own offs never count: idle action off, an open window, a compressor group, climate control switched off, and an off that RoomMind sent and the device shows late. Nor does an off within five minutes of RoomMind switching the device to another mode, counted from its last try (a device can fall back to off after a failed switch-on, cloud integrations sometimes only minutes later), or within a minute of any RoomMind command (some units switch off by themselves on a command). An off pressed in those moments is lost, as is one on a unit RoomMind keeps off between runs (idle action off): the unit does not change, so there is nothing to see.
- After a device was unavailable, or after a room was not controlled for a while (e.g. its area was deleted), the first setpoint it reports is not taken over, and the first state it reports counts as no switch, also when the outage was shorter than RoomMind's 30-second cycle.
- While climate control is off for the room or globally, nothing is taken over: RoomMind sends no commands then, the device keeps whatever is set on it.

## Setpoint Mode: Proportional vs Direct

`Setpoint mode` is relevant for thermostat/TRV devices in `Full Control` rooms.

### Proportional

RoomMind decides from your room sensor when the room needs heat. While heating, the TRV gets a raised setpoint, in most cases close to its maximum (around `30°C`); a TRV opens its valve fully anyway once its setpoint is a little above its own reading. Once the room sensor shows the target, RoomMind switches the TRV off (or to whatever `When idle` says). So the radiator runs at full power in runs rather than at a steady partial output, and the TRV setpoint does not tell how much heat the room needs. If something else reads the TRV setpoint, for example an automation that sets the flow temperature, use `Direct` for that TRV, or read the valve opening or the `hvac_action` of the room climate entity instead. For a steady partial opening, see [Direct Valve Control](#direct-valve-control-trvs).

Best for:

- radiator valves / TRVs
- devices that need an exaggerated setpoint to actually deliver heat

### Direct

RoomMind sends the real target temperature and lets the device regulate itself.

Best for:

- space heaters
- pellet stoves
- devices with their own thermostat logic that should stay in control internally

An AC in `Direct` mode decides itself when its compressor runs. Once a run has started, RoomMind leaves it to the AC to end it, as long as the AC reports that it is still heating or cooling (`hvac_action`): RoomMind does not switch it off just because the room has reached the target, only when the room is 0.5 °C past it or, in `Auto` rooms, reaches the target of the other side. This needs every AC in the room set to `Direct` and, for heating, no TRVs in the room. ACs that report no `hvac_action` are switched off at the target after the minimum run time, as before.

#### Setpoint offset

Some devices measure the room differently than your room sensor, for example an AC mounted near the floor that cools its own sensor. With `Direct` and an external room sensor you can set a `Setpoint offset` (-10 to +10 °C, step 0.5, default 0). It is added to the room target before the target is sent to the device, for heating and cooling alike.

- Device reads **colder** than the room: use a **negative** value.
- Device reads **warmer** than the room: use a **positive** value.

Example: the room target is 24°C. While cooling, the device thinks the room is 2° colder than it is and switches off too early. Set the offset to `-2`: the device receives 22°C and keeps running until the room is really at 24°C.

A TRV that measures on its body, next to the radiator, can read several degrees above the room once the radiator is hot and close on its own before the room is warm. A larger positive offset keeps its valve open, so the room sensor decides when to stop.

On an AC with the `Setback` idle action the idle setpoint is the target + offset - 2 °C while heating (target + offset + 2 °C while cooling), so a large offset keeps the AC working while idle: offset +10 and target 21 °C give 29 °C. With large offsets use `Turn off` as the idle action. The same applies to a TRV in `Setback`; `Turn off` and `Low setpoint` do not use the offset.

The offset is applied before the device limits (`min_temp`/`max_temp`) and the step rounding, and it is kept for the `Setback` idle action. It has no effect in `Proportional` mode. The field is only offered in rooms with an external room sensor, because Managed rooms have no reference to correct against; an old value stays ignored there. On Fahrenheit systems the field is shown in °F.

#### Learned sensor offset (ACs)

An AC regulates on the sensor in its indoor unit. A wall unit under the ceiling often reads the warm layer: warmer than the room sensor while it runs, and warmer still once it stops. RoomMind learns this offset per AC from the device's `current_temperature`, separately for heating, cooling and idle, while the device is switched on and reports that state in `hvac_action` (readings from the first 4 minutes after a start or stop are skipped; a device that is off, or in fan or dry mode, teaches nothing). Once an offset has 10 readings, it is applied in steps of 0.5 °C (an offset below 0.25 °C changes nothing, and the applied step only moves when the learned value has moved clearly), and an AC in `Proportional` mode gets its setpoints in its own frame: the proportional heating and cooling setpoint and the setpoint kept during the compressor min-run use the heating or cooling offset, and the `Setback` idle setpoint uses the idle offset. The device then stops and restarts where the room, not its own sensor, is at the intended temperature.

This only applies in rooms with an external room sensor and to devices that report `hvac_action`. `Direct` devices keep the offset you set yourself. Offsets beyond ±4 °C are ignored as a misplaced or broken sensor. The learned values are in the diagnostics download (`ac_head_offsets`).

#### Max. boost (ACs)

In `Proportional` mode an AC that heats gets a raised setpoint, up to one step below its maximum, so it blows at full speed until the room is warm. `Max. boost` limits how far above the room target RoomMind may set it (below the target while cooling), for example `3` gives at most 24 °C for a target of 21 °C. Empty means no own limit (the default). The learned sensor offset comes on top, so the unit still stops where the room, not its own sensor, is at the target.

A small value keeps the fan quieter but heats more slowly. Below about 3 °C an inverter may reach its own setpoint and stop before the room is warm, so the field accepts 2 to 15 °C. The priority slider limits ACs as well, but only near `Efficiency` (3 °C at 0 %); the tighter of the two applies. The field is offered for ACs in `Proportional` mode with an external room sensor; on Fahrenheit systems it is shown in °F.

When the room is only a little below its target and RoomMind has no real heating demand for it (for example with the slider towards `Efficiency`), a room heated by ACs alone heats at the lowest power instead of full power, as cooling already did. Rooms with TRVs keep full power there.

#### Upper device limit

In `Proportional` mode the boosted heating setpoint stays one step (`target_temp_step`, 0.5 °C if the device reports none) below the device's `max_temp`, and never below the room target. Some integrations reject exactly their own `max_temp`, which made the Dyson Heat/Cool purifier ignore the 37°C setpoint. Home Assistant also shows `max_temp` rounded in its own unit: a device that works in °C up to 33.3 °C shows 92 °F in a °F setup, and 92 °F is 33.33 °C, which Home Assistant rejects. So no setpoint is sent at or above `max_temp` at all: a room target, a `Direct` target plus offset or a parked side of a range setpoint that reaches it gets the same step below. The cooling floor (`min_temp`) is unchanged.

#### Limits that depend on the mode (ACs)

Some units report one range for all modes but take a narrower one in a mode: a heat pump reports 8 °C as its minimum (its heating range) and keeps its last setpoint when sent 8 °C in cool mode, with or without an error. RoomMind checks the setpoint a `Proportional` AC reports after the boosted setpoints it sends in the mode the unit already runs in. If the unit still shows its setpoint from before 10 minutes after a value went out (cloud integrations often report a few minutes late, and a failed call may just be a lost connection), RoomMind sends the room target instead, so the unit cools or heats again. If the unit held a value deeper than the room target meanwhile, for example one that shows 16 °C when sent 8 °C, it keeps getting that value. A value within one step (at least 0.5 °C or 1 °F) of what the unit shows never counts as ignored, because the unit may just round it. An hour later RoomMind sends the full boost again, then after 2, 4 and so on up to 24 hours while the unit keeps ignoring it; if the unit takes it, the limit is gone, so a lost command or a changed device setting does not keep the boost limited. A unit that ignores it again keeps its setpoint for those 10 minutes. A command that times out counts as no answer. A room target the unit does not take either (a custom 12 °C on that heat pump) still goes out as before. RoomMind keeps this per device for heating and cooling separately until Home Assistant restarts; a unit that takes the boost is never limited. TRVs, `Direct` devices and units in `heat_cool`/`auto` are not checked.

## Direct Valve Control (TRVs)

Some TRVs let Home Assistant set the valve opening itself through `number` entities, for example the SONOFF TRVZB in Zigbee2MQTT (`valve_opening_degree` and `valve_closing_degree`). With a setpoint, a TRV opens its valve fully as soon as it wants heat, so the radiator runs at full power in short bursts. With direct valve control RoomMind holds the valve at the opening the room needs, for example 30 %, for as long as it is needed.

To use it, open the TRV in the room's device list and switch on `Direct valve control`. RoomMind finds the opening and closing degree entities of the device itself. Only if it cannot recognise them (for example after renaming the entities), you pick both by hand instead of the switch. The option is only shown in rooms with an external room sensor, for TRVs whose device has `number` entities.

The SONOFF TRV-ZBT (gen2) names its two values differently in Zigbee2MQTT: `heating_valve_position` and `idle_valve_position`. Its second value is not a closing degree but the valve opening while the TRV does not heat. Pick `heating_valve_position` as the opening degree and `idle_valve_position` as the second value, then set `Second value is` to `Opening while idle`. Left at `Closing degree`, the valve stays open whenever the room needs no heat.

How it behaves (TRVs with one valve position entity differ in how a position is held and handed back, see [below](#trvs-with-a-single-valve-position-entity)):

- While heating, RoomMind sets the opening degree to the heating power and the closing degree to `100 - opening` (with `Opening while idle`: both to the heating power), so the valve stays at that position whatever the TRV's own controller decides. The TRV keeps getting its proportional setpoint as before. The setpoint mode does not apply to these TRVs.
- In a room that heats only through TRVs with direct valve control (no heat-capable AC that heats along, no underfloor heating), a running room keeps heating at the target with the power that holds it there, instead of stopping and restarting below it. The opening is the share of full heating power the learned room model needs to hold the target (losses minus sun and occupancy), plus 100 % per 1 °C below the target; above the target it drops until the valve closes. A new run still starts only below the start hysteresis, and pre-heating ahead of a schedule block works as for other TRVs. The heating power shown in the room is the opening RoomMind computes; the valve follows it within the limits below.
- To spare battery and motor noise, a new position goes out only if it differs by at least 5 % and at the earliest 10 minutes after the last move; a changed room target goes out at once.
- During a boiler min-run hold (compressor group) the valve runs at 15 % right away.
- When the room stops heating, RoomMind hands the valve back to the TRV: both degrees to 100 % (the device default; with `Opening while idle`: opening 100 %, idle position 0 %, so the valve closes while the TRV does not heat) and the configured idle action switches the TRV off as usual.
- The valve is also handed back this way when you switch it off (or clear the fields), remove the TRV or the room, switch climate control off, reload or remove the integration, or the room has no external sensor (`Managed` mode). When RoomMind lets go of a heating TRV this way, the TRV also gets the room target as its setpoint, so it works like a normal thermostat again instead of heating on RoomMind's raised setpoint. Degrees you change by hand afterwards stay as you set them until the next restart or reload; to set them yourself for good, switch direct valve control off. While RoomMind controls the valve, a limit you set on the degrees yourself (for example for hydraulic balancing) is overwritten: RoomMind uses the full range.
- In such a room the valve closes at the latest 0.5 °C above the target. In mixed rooms the valve follows the heating power of the normal on/off rules.
- During the first days, while the room model learns, RoomMind controls the room with simple on/off rules and the valve opens fully when heating.

### TRVs with a single valve position entity

Some TRVs have one `number` entity that is the valve position itself and no second value, for example the Bosch Radiator Thermostat II (BTH-RA) in Zigbee2MQTT (`pi_heating_demand`). Set `Second value is` to `Not present` and pick that entity as the valve position.

These TRVs differ from the ones above in two ways:

- A written position holds only for a while: a BTH-RA moves the valve by its own controller again 15 minutes after the last write. RoomMind therefore sends the position it holds again every 10 minutes, also when it has not changed. That is one write per TRV every 10 minutes while the room heats; the motor does not move for it.
- There is no device default to hand back. When the room stops heating or RoomMind lets go of the valve (switched off, room removed, climate control off, reload), it sets the position to 0 % (closed) and leaves the rest to the TRV: its own controller moves the valve again after its timeout, on a BTH-RA within 15 minutes. A written position also survives the TRV being switched off and a restart of Home Assistant, so once after a start RoomMind closes a valve it finds open while the room is not heating. After that a valve RoomMind has not written is left alone.

Use this mode only for TRVs that take the valve back by themselves. One that keeps a written position for good would stay closed after RoomMind lets go, until you set the position yourself.

### TRVs that take a valve position only while switched off

Some TRVs refuse a valve position while their climate entity is in `heat` and take it only while it is off, for example the Shelly TRV BLE through ZHA (`number.<name>_valve_position`). For these, pick the valve position entity with `Second value is` set to `Not present` (see above) and switch on `Thermostat stays off`; the switch appears only in that mode.

- While the room heats, RoomMind switches the TRV off and sets the valve position; the TRV gets no setpoint. While the room does not heat, the valve is set to 0 % and the TRV stays off.
- `When idle` does not apply: a low setpoint would switch the TRV to `heat`, where it refuses the closing position. The setting is hidden for these TRVs.
- When RoomMind lets go of a valve it holds (direct valve control switched off, room removed, climate control off, reload), it closes the valve and switches the TRV to `heat` with the room target, so it works as a normal thermostat again.
- Without an external room sensor (`Managed` mode) RoomMind does not hold the valve: the TRV is switched to `heat` and regulates by its own setpoint, and it is switched off while the room does not heat.

A valve does not deliver heat in proportion to its opening: many radiators give most of their output at a small opening. RoomMind learns the room's response at the openings it actually uses.

## Idle Behavior: Off, Fan Only, Setback

`When idle` applies to `Climate Device` entries.

### Turn off

RoomMind turns the device off, or falls back to the device's minimum/off-like behavior if true off is not supported.

### Fan only

RoomMind keeps the device running in fan mode without active heating/cooling.

Useful when you want:

- air circulation
- less harsh on/off transitions

### Setback

RoomMind keeps the current HVAC mode active, but moves the target away from the room target:

- heating setback = `heat target - distance`
- cooling setback = `cool target + distance`

The distance is set per device in **Distance from target** (below the idle setting, 0-10 °C). Left empty it is 2 °C, or 0 °C for a TRV in `Direct` mode in a room with an external sensor: that TRV then holds the target itself and evens out small dips between RoomMind's runs on its own sensor. A small distance suits devices that stop their compressor with a large one, or underfloor heating that should hold close to the target. While the room heats or cools without the device (another heat source runs, the room cools, a compressor group holds it off), the distance is at least 2 °C, so a device set to hold the target does not heat along.

A `Direct` device's own offset and, for ACs, the learned idle sensor offset (see [Learned sensor offset](#learned-sensor-offset-acs)) are added to it.

This lets the device back off instead of shutting off completely, so short pauses between runs don't turn into off/on cycles.

Some ACs take a narrower range than they report: an AC that reports 16 °C as its minimum may keep heating at its last setpoint when sent 16 °C in heat mode. RoomMind checks the setpoint the device reports at least three minutes after each setback. If the device still shows its setpoint from before, RoomMind tries one step closer to the target (the device's step, at least 0.5 °C or 1 °F), up to one step below the target (above it while cooling). A setback within one step of the target is sent without this check. If the device holds a value of its own in between (for example 17 °C), that value is the setback. If no value short of the target is taken, the device is turned off for that setback. A command that times out counts as no answer, and after an error the same value is sent once more before RoomMind moves on. RoomMind remembers the value per device and heating/cooling side, so it does not try again every night, and a higher target (comfort instead of eco) still idles at its normal setback when the device takes it.

By default the device stays on in setback however long the pause is. With **Turn off after an hour without demand** (below the idle setting) long pauses end in off: once the room has had no heating or cooling demand for an hour, and RoomMind's plan expects no run in the device's mode for the next hour, the device is turned off. When demand returns, RoomMind switches it back on as usual. This needs the predictive control (Full Control with an external sensor and a trained model). In Managed Mode, with `Simple` control, or while the model is still learning, the setback stays until the next run.

While a window is open, a device in setback goes to its minimum (its maximum while cooling) instead of the setback, so it does not heat or cool into the open window. A minimum the device does not take is replaced by the value RoomMind has learned for it; the step-by-step check above does not run while the window is open. A value the device keeps by itself is accepted down to its normal setback, anything closer to the target is sent again.

## Idle Behavior for Thermostats: Off, Low, Setback

`When idle` also applies to `Thermostat` / TRV entries, with different options.

### Turn off

RoomMind sends the TRV to its `off` state.

Some integrations show `off` as soon as the command is sent, whether or not the device got it (Zigbee2MQTT does). A battery TRV that misses the command keeps heating behind that `off`. If a device still reports `heating` (or `cooling`) 5 minutes after RoomMind switched it off, RoomMind sends the off again, every 10 minutes, at most 3 times, and logs a warning. This only happens for devices that have shown before that they report the end of a run within those 5 minutes, so devices whose reported activity does not follow their mode are never sent anything extra. A device that does not stop after 3 sends gets a second warning and no more resends until it proves itself again. Home Assistant restarts start that learning over.

### Low

RoomMind keeps the TRV in its current heating mode but lowers the setpoint to the device's minimum temperature.

Useful for battery-powered Zigbee TRVs that enter deep sleep when set to `off` and then stop reacting to commands. `Low` keeps the valve responsive while effectively stopping heating.

### Setback

Works as for ACs (see [Setback](#setback) above): the TRV stays in heat with its setpoint at the distance below the room target, so it evens out small dips itself. A TRV in `auto` is set to `heat` with the setback. TRVs take any setpoint in their range, so RoomMind does not step towards the target for them: a TRV that still shows the raised setpoint of the run that just ended (above the target) three minutes after the setback is turned off for that pause, and nothing is remembered. A TRV that still shows an earlier target or setback, for example after the switch to eco at night, gets the setback again after ten minutes. A value the TRV shows by itself short of the target (for example a firmware minimum while the window is open) is kept and not sent again.

## AC Drying

`Settings -> AC drying` (with a per-device override in `Devices`) keeps an AC's indoor fan running for a while after cooling stops, before the unit really switches off.

Drying the inside of the AC this way cuts down on biofilm buildup and a musty smell on the next cooling start. It is off by default.

### Turning it on

- Enable it globally in `Settings -> AC drying`.
- Or override a single device in `Devices`: `As global`, `Always on`, or `Always off`. Only `Climate Device` / AC entries offer this; radiator thermostats have nothing to dry.

Drying time, the minimum cooling time before a run is worth it, an optional drain delay, drying mode (`fan_only` or `dry`), and fan speed are all configurable, both globally and per device. A device left on its default values falls back to the global setting.

### While it runs

- A returning cooling demand cancels the run immediately and the AC goes straight back to cooling.
- A returning heating demand cancels it too, and resets the tracked wetness for that room's ACs.
- A running or draining device shows a badge with the remaining time on the room's status.

### Relation to `When idle`

If a drain delay is configured, a run normally holds the device off first so condensate can drain, then switches to the fan. With `When idle` set to `Setback` the device is never actually off, so the drain step is skipped and the run starts directly in the fan phase. Once the run is over, the device goes back to the heat or cool mode it was in, and the setback continues.

### Relation to an explicit shutdown

An explicit shutdown, `Action when schedule is off` or `Action when away` set to `Turn off devices`, overrides `When idle` (described in the next section) so a device cannot stay fanning or set back indefinitely. AC drying is different: an explicit shutdown does not block it. A run can start fresh or keep going, and always finishes normally, before the device goes off.

## When "Turn off devices" Overrides `When idle`

`When idle` describes what a device should do while the room simply has no heating or cooling demand. It does **not** apply when you explicitly shut a room down via:

- `Settings → Control → Action when schedule is off` set to `Turn off devices`
- `Settings → Presence → Action when away` set to `Turn off devices`

In those cases RoomMind turns the devices off even if `When idle` is set to `Fan only` or `Setback`. Otherwise an AC would keep circulating air after the schedule ended.

The single exception is `Low` on thermostats: it stays active because the affected TRVs stop responding after being set to `off`. Lowering the setpoint to the device minimum already stops all heat output.

## Smart Source Selection

`Smart source selection` only appears when a room has:

- at least one `Thermostat` / TRV
- at least one `Climate Device` / AC
- an external temperature sensor

In that case RoomMind can decide which source should heat:

- TRV / boiler side
- AC / heat pump side
- or both, when the gap is large

It uses temperature gap and outdoor conditions to make that choice.
