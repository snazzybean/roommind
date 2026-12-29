# Repository Coverage

[Full report](https://htmlpreview.github.io/?https://github.com/snazzybean/roommind/blob/python-coverage-comment-action-data/htmlcov/index.html)

| Name                                                               |    Stmts |     Miss |   Cover |   Missing |
|------------------------------------------------------------------- | -------: | -------: | ------: | --------: |
| custom\_components/roommind/\_\_init\_\_.py                        |      153 |       84 |     45% |41-43, 49-76, 99-100, 106-144, 149-163, 179-202, 233, 237-241, 247-248, 270-271 |
| custom\_components/roommind/binary\_sensor.py                      |       80 |        0 |    100% |           |
| custom\_components/roommind/climate.py                             |      497 |        1 |     99% |       748 |
| custom\_components/roommind/config\_flow.py                        |       11 |       11 |      0% |      3-23 |
| custom\_components/roommind/const.py                               |      333 |        0 |    100% |           |
| custom\_components/roommind/control/\_\_init\_\_.py                |        0 |        0 |    100% |           |
| custom\_components/roommind/control/analytics\_simulator.py        |      256 |        2 |     99% |   93, 126 |
| custom\_components/roommind/control/direct\_valve.py               |      237 |        0 |    100% |           |
| custom\_components/roommind/control/mpc\_controller.py             |     2048 |       56 |     97% |356, 534-535, 541-542, 554-564, 1163-1165, 1389-1390, 1399-1400, 1780, 2712, 2952, 2955, 3080-3082, 3108-3110, 3112-3123, 3166, 3376-3378, 3477-3479, 3508-3510, 4031, 4043-4050, 4106, 4127, 4269, 4271, 4282, 4284, 4289, 4294, 4316, 4318 |
| custom\_components/roommind/control/mpc\_optimizer.py              |      591 |        4 |     99% |910, 1021, 1169, 1301 |
| custom\_components/roommind/control/residual\_heat.py              |       65 |        1 |     98% |        85 |
| custom\_components/roommind/control/solar.py                       |       83 |        1 |     99% |        75 |
| custom\_components/roommind/control/thermal\_model.py              |      586 |        2 |     99% | 553, 1372 |
| custom\_components/roommind/coordinator.py                         |     2561 |       57 |     98% |375-376, 1279, 1357-1359, 1366-1367, 1398-1399, 1438, 1444-1447, 1495, 1501-1502, 1560, 1644-1645, 2490, 2492, 3222, 3295, 3332-3333, 3384, 3603, 3846-3849, 4495, 4504, 4541, 4548, 4554, 4794, 4799-4804, 4808, 4836, 5068, 5104-5105, 5146, 5236, 5338, 5486-5487, 5506, 5572-5573, 5592-5597, 5614-5615 |
| custom\_components/roommind/deprecation.py                         |       56 |        0 |    100% |           |
| custom\_components/roommind/diagnostics.py                         |      270 |        0 |    100% |           |
| custom\_components/roommind/managers/\_\_init\_\_.py               |        0 |        0 |    100% |           |
| custom\_components/roommind/managers/ac\_coil\_dry\_manager.py     |      297 |        0 |    100% |           |
| custom\_components/roommind/managers/ac\_dry\_manager.py           |      212 |        0 |    100% |           |
| custom\_components/roommind/managers/air\_quality\_manager.py      |      148 |        0 |    100% |           |
| custom\_components/roommind/managers/battery\_manager.py           |      219 |        0 |    100% |           |
| custom\_components/roommind/managers/boost\_limit\_tracker.py      |      144 |        0 |    100% |           |
| custom\_components/roommind/managers/circulation\_manager.py       |      198 |        0 |    100% |           |
| custom\_components/roommind/managers/command\_backoff.py           |       53 |        0 |    100% |           |
| custom\_components/roommind/managers/compressor\_group\_manager.py |      353 |        3 |     99% |196, 369, 469 |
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
| custom\_components/roommind/managers/shared\_device\_controller.py |      385 |       15 |     96% |159, 260, 409-410, 483-484, 589-590, 607-612, 655-656, 674 |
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
| custom\_components/roommind/store.py                               |      226 |        0 |    100% |           |
| custom\_components/roommind/switch.py                              |      122 |        0 |    100% |           |
| custom\_components/roommind/utils/\_\_init\_\_.py                  |        0 |        0 |    100% |           |
| custom\_components/roommind/utils/area\_utils.py                   |       48 |        6 |     88% | 60-64, 67 |
| custom\_components/roommind/utils/device\_utils.py                 |      267 |        0 |    100% |           |
| custom\_components/roommind/utils/history\_store.py                |      186 |        2 |     99% |   100-101 |
| custom\_components/roommind/utils/mold\_utils.py                   |       34 |        0 |    100% |           |
| custom\_components/roommind/utils/notification\_utils.py           |      147 |        0 |    100% |           |
| custom\_components/roommind/utils/presence\_utils.py               |       59 |        0 |    100% |           |
| custom\_components/roommind/utils/price\_utils.py                  |      231 |        3 |     99% |99, 207, 221 |
| custom\_components/roommind/utils/schedule\_utils.py               |      368 |        3 |     99% |   565-567 |
| custom\_components/roommind/utils/sensor\_utils.py                 |       45 |        1 |     98% |        31 |
| custom\_components/roommind/utils/temp\_utils.py                   |       26 |        0 |    100% |           |
| custom\_components/roommind/websocket\_api.py                      |      509 |        6 |     99% |908, 911, 929, 1050, 1319-1324 |
| **TOTAL**                                                          | **15644** |  **279** | **98%** |           |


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