# Heat sources and the boiler room

*Polski: [docs/pl/kotlownia.md](pl/kotlownia.md)*

RoomMind can run the heat source behind the rooms: a pellet, pea-coal or manual-fed boiler, a gas, oil or
electric boiler, a heat pump or a water-jacket fireplace. Each heat source has a **drawn, live boiler-room
schematic**: the boiler with its feeder, pumps, valves, buffer, hot-water cylinder, solar collectors, a second
heat source and every heating circuit with the rooms it feeds. The drawing is not a picture: it is built from
your layout and animated from Home Assistant entities.

<p align="center"><img src="images/boiler-room-schematic.png" alt="Live boiler-room schematic of a pellet boiler with hopper and feeder on the left, cylinder with solar coil, four-way valve, buffer, fireplace, radiators and underfloor heating" width="900"></p>

<p align="center"><img src="images/boiler-room-tour.gif" alt="Tour: wizard, preview mode, editing the running boiler room" width="900"></p>

## Quick start

1. **Heat sources → Add heat source.** A short wizard asks one question per screen, and only what fits the
   source you picked:

   1. What heats the house (pellet, pea coal, manual-fed, gas, oil, electric, heat pump, fireplace)
   2. Fuel (manual-fed boilers) · feeder side (pellet and pea coal)
   3. Boiler power in kW
   4. Open or sealed system, with a hint how to tell
   5. Overheat protection (sealed system with solid fuel)
   6. Pump by the boiler or gravity circulation
   7. Return protection: four-way valve, thermostatic or motorised three-way valve, bypass pump
   8. Buffer tank, hydraulic separator, plate heat exchanger or nothing (with the buffer size)
   9. Hot water: cylinder with a coil, separate electric water heater, coil in the buffer, instantaneous
   10. How the cylinder is charged (pump, diverter valve, gravity) and its extras (circulation, immersion heater)
   11. Solar collectors (for hot water or the buffer)
   12. A second heat source
   13. Heating circuits, then which of them have a mixing valve
   14. Fuel price, for the costs

   Every answer has a default that fits the source, so *Next* alone already gives a working boiler room. The
   last screen shows the drawing. *Skip* opens the ready layouts or an empty schematic (only the boiler).

   <p align="center"><img src="images/boiler-room-wizard.png" alt="Setup wizard question: open or sealed system" width="620"></p>

2. **Preview mode.** Right after it is created the boiler room runs as if everything worked: the boiler
   burns, pumps turn, water flows and the typical temperatures are shown. A note on top says to click
   **Edit schematic** and assign the entities. The first assigned entity switches the drawing to real data.
3. **Edit schematic → click a part** (boiler, pump, valve, sensor, hopper, cylinder…). Its box on the right
   takes the Home Assistant entity and the part's settings. *Add to schematic* adds what is still missing;
   a part that needs another one brings it along (solar on hot water adds a twin-coil cylinder, a buffer
   heater adds the buffer). The ✕ in a part's box removes it.

   <p align="center"><img src="images/boiler-room-editor.png" alt="Schematic editor with the boiler pump selected and the add-to-schematic palette" width="900"></p>

4. **Circuits and rooms.** A new circuit starts minimal, without a pump, valve or sensors, because most
   radiator circuits have none of their own. Tick the rooms it feeds; their radiator valves and underfloor
   thermostats are assigned on their own.
5. **Settings › Boiler room** (the gear on the heat-source card leads there): fuel and prices, gas, oil and
   energy meters, the electric water heater, the boiler-room electricity (pumps, controller, feeder),
   maintenance and alarms.

   <p align="center"><img src="images/boiler-room-settings.png" alt="Boiler room settings: fuel, energy and costs" width="720"></p>

The wand icon on the card runs the wizard again with your answers; rooms, entities and circuit names stay.

## What the drawing shows

- Pipe colour is temperature: blue cold, purple warm, red hot. Moving dashes are flow and run faster with the
  pump speed or the measured flow. Flame, smoke and blower follow burner power, flue temperature and fan speed.
- Under each heat emitter: its rooms and their temperatures; an orange frame while those rooms call for heat.
- **Safety states pulse**: overheating (cooling coil open, pumps forced on), burn-back in the feeder, flue gas
  too hot, cold return (condensation), underfloor too hot (its pump stops), frost risk, fire out, heat-pump
  defrost.
- **Warnings** check the layout and the live data, e.g. solid fuel without return protection, sealed system
  without a thermal discharge valve, underfloor heating without a mixing valve, a valve without a pump, a
  circuit without rooms. Clicking a warning highlights the part.

<p align="center">
  <img src="images/boiler-room-gas-en.png" alt="Gas boiler with diverter valve, hydraulic separator, radiators and underfloor heating" width="440">
  <img src="images/boiler-room-heat-pump.png" alt="Heat pump with buffer" width="440">
</p>

## Energy and costs

| Source | Counted from | Price |
| --- | --- | --- |
| Pellet, pea coal, wood | fuel sensor (kg, g, t), feeder run time × kg/h, manual log, or power ÷ calorific value | per tonne |
| Gas | gas meter (m³, l, kWh) or power ÷ calorific value (kWh/m³) | per m³ |
| Heating oil | oil meter (l, m³, kWh) or power ÷ calorific value (kWh/l) | per litre |
| Electric boiler, heat pump | energy meter (Wh/kWh/MWh) or power sensor (W/kW/MW), else stages × stage power, heat pump ÷ COP | per kWh |
| Electric water heater / immersion heater | its meter, else run time × rated power | electricity |
| Boiler-room electricity (pumps, controller, feeder) | energy or power sensor | electricity |

Electricity uses its own price, else the fuel price of an electric source, else the room price entity. The
total cost of the boiler room adds them up. Efficiency of combustion sources is estimated from the flue
temperature (Siegert) when a flue sensor is assigned.

## Entities and services

Each heat source adds sensors (state, supply, return, hot water and flue temperature, delta T, heat output,
fuel burn rate, fuel and cost today and in total) and, for solid fuel, the fuel left in the hopper, the ash pan
fill and the chimney soot load. Binary sensors report an overheat alarm and when a refill, emptying the ash
pan or cleaning the chimney is due. Names follow the language of Home Assistant (Polish or English).

- `roommind.log_heat_plant_fuel`: add a refill or log burned fuel in kg (handy for an NFC tag in the
  boiler room).
- `roommind.confirm_heat_plant_maintenance`: confirm a refill, emptied ash pan or cleaned chimney; resets its
  counter and closes the notification.

## Entity filter

Settings › General › *Filter entities* (asked once on first start): entity pickers then list only entities
that fit, e.g. temperature sensors for a temperature, energy meters for energy, switches for a pump.

## Learning boiler model

See [Humidity and heat-source MPC](humidity-and-boiler-mpc.md#heat-sources).
