# Humidity and heat-source MPC

*Polski: [docs/pl/mpc-nawilzanie-i-ogrzewanie.md](pl/mpc-nawilzanie-i-ogrzewanie.md)*

RoomMind controls room temperature with a learned model and model predictive control (MPC). The same
approach runs **humidifiers and dehumidifiers** per room, and a separate learning model watches each
**heat source**.

## Humidifiers and dehumidifiers

### What you set per room

| Setting | Meaning |
| --- | --- |
| Humidifier / dehumidifier entity | `humidifier.*`, `switch.*` or `input_boolean.*` that RoomMind runs. An AC with a dry mode and a ventilation entity can dry as well (ventilation only while the outdoor air is drier). |
| Humidity mode | auto (both ways), humidify only, dehumidify only |
| Comfort and eco band | lower limit (humidify below it) and upper limit (dry above it), separately for comfort and eco; away band for presence *away* |
| Humidity schedules | own list of HA schedules with a selector, like the temperature schedules. A block can set `humidify_humidity`, `dehumidify_humidity` or one `humidity`, or `humidifier: false` to keep the humidifier off (e.g. at night). |
| Pre-humidify | start before a schedule block raises the lower limit, up to 2 h ahead |
| Setpoint mode | *proportional*: the device target moves between the room target and a boost value with the MPC power; *direct*: the target plus an offset |

Settings › Mold protection › *Predictive humidity control (MPC)* switches it on or off for all rooms (on by
default); the same page holds the default humidity limits.

### How it works

Each room has a first-order moisture model: the room humidity relaxes towards the outdoor air's humidity
converted to room temperature (absolute humidity), the humidifier adds, the dehumidifier, the AC dry mode or
drying ventilation remove, and people add a little. An Extended Kalman Filter learns four rates online from
the room humidity sensor: air exchange, humidifying rate, drying rate and the gain while the room is
occupied. An open window is learned as a stronger air exchange.

As long as the model is unsure (its prediction spread is too wide), the room runs on simple limits with
hysteresis. Once it is trained, the MPC plans the next 2 hours in 5-minute blocks (longer for slow rooms, up
to 12 h): it weighs the distance from the band against the energy used, follows the schedule ahead, starts
humidifying early before a higher target and turns the device's power into its setpoint.

Without a room humidity sensor the device's own humidistat holds the target and RoomMind only switches it
and sets its target.

### Entity

Each room gets `humidifier.roommind_<area>` (*Room Humidity*): turn it on/off, set a target or pick a mode —
*normal* (schedule), *comfort*, *eco* or *manual* (hold the band in force). Attributes show the band, the
action, the MPC power, whether MPC is active and the model confidence, so automations and dashboards can use
them. The analytics page has a humidity model card next to the temperature model.

## Heat sources

Every heat source has its own online model, learned from the supply and return temperatures, burner or feeder
activity, flue temperature, radiator sensors and logged refills:

- heat-up rate while firing and cool-down rate in hold or idle (°C/h);
- effective combustion efficiency (Siegert stack loss and the hydraulic balance);
- burn rate in kg/h and kg/24 h and how it rises with colder weather;
- distribution loss between the boiler and the radiators (°C and %);
- a refill calibration factor (how much was really refilled against the counted use);
- the error of its one-step supply prediction, which gives the model confidence (0–1).

After about 20 observations with 8 of them while firing and a prediction error below 2.5 K the model counts as
ready. It then recommends a **weather-compensated supply temperature**: a heating curve anchored at your
target at 0 °C outside (0.85 K per K colder), ±2 K for how hard the rooms' MPC is pulling, and up to +4 K for a
measured pipe loss. The recommendation is shown in the boiler analytics next to the configured target; it does
not change the boiler on its own.

The heat-source manager also keeps solid-fuel boilers and fireplaces safe: they are never switched off on idle
but held in a low fire, pumps start above a minimum supply temperature and are forced on when overheating,
underfloor circuits stop when too hot, and hot water is charged with a differential and hysteresis.
