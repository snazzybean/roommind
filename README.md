# Repository Coverage

[Full report](https://htmlpreview.github.io/?https://github.com/snazzybean/roommind/blob/python-coverage-comment-action-data/htmlcov/index.html)

| Name                                                               |    Stmts |     Miss |   Cover |   Missing |
|------------------------------------------------------------------- | -------: | -------: | ------: | --------: |
| custom\_components/roommind/\_\_init\_\_.py                        |      153 |       84 |     45% |41-43, 49-76, 99-100, 106-144, 149-163, 179-202, 233, 237-241, 247-248, 270-271 |
| custom\_components/roommind/binary\_sensor.py                      |       80 |        0 |    100% |           |
| custom\_components/roommind/climate.py                             |      497 |        1 |     99% |       748 |
| custom\_components/roommind/config\_flow.py                        |       11 |       11 |      0% |      3-23 |
| custom\_components/roommind/const.py                               |      331 |        0 |    100% |           |
| custom\_components/roommind/control/\_\_init\_\_.py                |        0 |        0 |    100% |           |
| custom\_components/roommind/control/analytics\_simulator.py        |      256 |        2 |     99% |   93, 126 |
| custom\_components/roommind/control/direct\_valve.py               |      237 |        0 |    100% |           |
| custom\_components/roommind/control/mpc\_controller.py             |     1969 |       55 |     97% |353, 488-489, 495-496, 508-518, 1084-1086, 1308-1309, 1332, 1641, 2573, 2813, 2816, 2939-2941, 2967-2969, 2971-2982, 3025, 3232-3234, 3331-3333, 3362-3364, 3884, 3896-3903, 3959, 3980, 4122, 4124, 4135, 4137, 4142, 4147, 4169, 4171 |
| custom\_components/roommind/control/mpc\_optimizer.py              |      509 |        2 |     99% |  764, 875 |
| custom\_components/roommind/control/residual\_heat.py              |       62 |        0 |    100% |           |
| custom\_components/roommind/control/solar.py                       |       83 |        1 |     99% |        75 |
| custom\_components/roommind/control/thermal\_model.py              |      586 |        2 |     99% | 553, 1372 |
| custom\_components/roommind/coordinator.py                         |     2535 |       59 |     98% |372-373, 1253, 1331-1333, 1340-1341, 1372-1373, 1407, 1413-1416, 1464, 1470-1471, 1528, 1612-1613, 2441-2442, 2452, 2454, 3176, 3248, 3284-3285, 3336, 3555, 3798-3801, 4447, 4456, 4493, 4500, 4506, 4727, 4732-4737, 4741, 4769, 5001, 5037-5038, 5079, 5169, 5271, 5419-5420, 5439, 5505-5506, 5525-5530, 5547-5548 |
| custom\_components/roommind/deprecation.py                         |       56 |        0 |    100% |           |
| custom\_components/roommind/diagnostics.py                         |      270 |        0 |    100% |           |
| custom\_components/roommind/managers/\_\_init\_\_.py               |        0 |        0 |    100% |           |
| custom\_components/roommind/managers/ac\_coil\_dry\_manager.py     |      250 |        0 |    100% |           |
| custom\_components/roommind/managers/ac\_dry\_manager.py           |      212 |        0 |    100% |           |
| custom\_components/roommind/managers/air\_quality\_manager.py      |      148 |        0 |    100% |           |
| custom\_components/roommind/managers/battery\_manager.py           |      219 |        0 |    100% |           |
| custom\_components/roommind/managers/boost\_limit\_tracker.py      |      144 |        0 |    100% |           |
| custom\_components/roommind/managers/circulation\_manager.py       |      198 |        0 |    100% |           |
| custom\_components/roommind/managers/command\_backoff.py           |       53 |        0 |    100% |           |
| custom\_components/roommind/managers/compressor\_group\_manager.py |      344 |        3 |     99% |190, 363, 453 |
| custom\_components/roommind/managers/cover\_manager.py             |      227 |        0 |    100% |           |
| custom\_components/roommind/managers/cover\_orchestrator.py        |      305 |        3 |     99% |223, 698-699 |
| custom\_components/roommind/managers/damper\_manager.py            |      270 |        1 |     99% |       334 |
| custom\_components/roommind/managers/device\_setpoint\_tracker.py  |      214 |        0 |    100% |           |
| custom\_components/roommind/managers/ekf\_training\_manager.py     |       71 |        0 |    100% |           |
| custom\_components/roommind/managers/head\_offset\_tracker.py      |       77 |        1 |     99% |       108 |
| custom\_components/roommind/managers/heat\_source\_orchestrator.py |      127 |        0 |    100% |           |
| custom\_components/roommind/managers/humidity\_manager.py          |       99 |        0 |    100% |           |
| custom\_components/roommind/managers/master\_setpoint.py           |       43 |        0 |    100% |           |
| custom\_components/roommind/managers/mold\_manager.py              |      150 |        0 |    100% |           |
| custom\_components/roommind/managers/price\_manager.py             |       87 |        0 |    100% |           |
| custom\_components/roommind/managers/recent\_temps.py              |       66 |        0 |    100% |           |
| custom\_components/roommind/managers/residual\_heat\_tracker.py    |      202 |        4 |     98% |150, 153, 222-223 |
| custom\_components/roommind/managers/room\_fan\_manager.py         |       56 |        0 |    100% |           |
| custom\_components/roommind/managers/setback\_limit\_tracker.py    |      147 |        1 |     99% |       228 |
| custom\_components/roommind/managers/shared\_device\_arbiter.py    |      263 |        3 |     99% |215, 356, 378 |
| custom\_components/roommind/managers/shared\_device\_controller.py |      379 |       15 |     96% |158, 254, 389-390, 462-463, 568-569, 586-591, 634-635, 653 |
| custom\_components/roommind/managers/solar\_sensor\_manager.py     |      291 |        1 |     99% |       360 |
| custom\_components/roommind/managers/valve\_manager.py             |      114 |        3 |     97% |206, 214-215 |
| custom\_components/roommind/managers/weather\_manager.py           |       59 |        0 |    100% |           |
| custom\_components/roommind/managers/window\_manager.py            |       93 |        0 |    100% |           |
| custom\_components/roommind/repairs.py                             |       15 |        0 |    100% |           |
| custom\_components/roommind/sensor.py                              |       56 |        0 |    100% |           |
| custom\_components/roommind/services/\_\_init\_\_.py               |        0 |        0 |    100% |           |
| custom\_components/roommind/services/analytics\_service.py         |      226 |        0 |    100% |           |
| custom\_components/roommind/services/analytics\_stats.py           |      205 |        4 |     98% |80, 109, 117, 159 |
| custom\_components/roommind/services/model\_backtest.py            |       77 |        0 |    100% |           |
| custom\_components/roommind/store.py                               |      214 |        0 |    100% |           |
| custom\_components/roommind/switch.py                              |      122 |        0 |    100% |           |
| custom\_components/roommind/utils/\_\_init\_\_.py                  |        0 |        0 |    100% |           |
| custom\_components/roommind/utils/area\_utils.py                   |       48 |        6 |     88% | 60-64, 67 |
| custom\_components/roommind/utils/device\_utils.py                 |      267 |        0 |    100% |           |
| custom\_components/roommind/utils/history\_store.py                |      186 |        2 |     99% |   100-101 |
| custom\_components/roommind/utils/mold\_utils.py                   |       34 |        0 |    100% |           |
| custom\_components/roommind/utils/notification\_utils.py           |      147 |        0 |    100% |           |
| custom\_components/roommind/utils/presence\_utils.py               |       59 |        0 |    100% |           |
| custom\_components/roommind/utils/price\_utils.py                  |      231 |        3 |     99% |99, 207, 221 |
| custom\_components/roommind/utils/schedule\_utils.py               |      363 |        3 |     99% |   558-560 |
| custom\_components/roommind/utils/sensor\_utils.py                 |       29 |        1 |     97% |        25 |
| custom\_components/roommind/utils/temp\_utils.py                   |       26 |        0 |    100% |           |
| custom\_components/roommind/websocket\_api.py                      |      509 |        6 |     99% |908, 911, 929, 1050, 1319-1324 |
| **TOTAL**                                                          | **15357** |  **277** | **98%** |           |


## Setup coverage badge

Below are examples of the badges you can use in your main branch `README` file.

### Direct image

[![Coverage badge](https://raw.githubusercontent.com/snazzybean/roommind/python-coverage-comment-action-data/badge.svg)](https://htmlpreview.github.io/?https://github.com/snazzybean/roommind/blob/python-coverage-comment-action-data/htmlcov/index.html)

This is the one to use if your repository is private or if you don't want to customize anything.

### [Shields.io](https://shields.io) Json Endpoint

[![Coverage badge](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/snazzybean/roommind/python-coverage-comment-action-data/endpoint.json)](https://htmlpreview.github.io/?https://github.com/snazzybean/roommind/blob/python-coverage-comment-action-data/htmlcov/index.html)

Using this one will allow you to [customize](https://shields.io/endpoint) the look of your badge.
It won't work with private repositories. It won't be refreshed more than once per five minutes.

### [Shields.io](https://shields.io) Dynamic Badge

[![Coverage badge](https://img.shields.io/badge/dynamic/json?color=brightgreen&label=coverage&query=%24.message&url=https%3A%2F%2Fraw.githubusercontent.com%2Fsnazzybean%2Froommind%2Fpython-coverage-comment-action-data%2Fendpoint.json)](https://htmlpreview.github.io/?https://github.com/snazzybean/roommind/blob/python-coverage-comment-action-data/htmlcov/index.html)

This one will always be the same color. It won't work for private repos. I'm not even sure why we included it.

## What is that?

This branch is part of the
[python-coverage-comment-action](https://github.com/marketplace/actions/python-coverage-comment)
GitHub Action. All the files in this branch are automatically generated and may be
overwritten at any moment.