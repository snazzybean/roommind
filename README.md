# Repository Coverage

[Full report](https://htmlpreview.github.io/?https://github.com/snazzybean/roommind/blob/python-coverage-comment-action-data/htmlcov/index.html)

| Name                                                               |    Stmts |     Miss |   Cover |   Missing |
|------------------------------------------------------------------- | -------: | -------: | ------: | --------: |
| custom\_components/roommind/\_\_init\_\_.py                        |      152 |       83 |     45% |41-43, 49-76, 99-100, 106-144, 149-162, 178-201, 232, 236-240, 246-247, 266-267 |
| custom\_components/roommind/binary\_sensor.py                      |       80 |        0 |    100% |           |
| custom\_components/roommind/climate.py                             |      495 |        1 |     99% |       746 |
| custom\_components/roommind/config\_flow.py                        |       11 |       11 |      0% |      3-23 |
| custom\_components/roommind/const.py                               |      287 |        0 |    100% |           |
| custom\_components/roommind/control/\_\_init\_\_.py                |        0 |        0 |    100% |           |
| custom\_components/roommind/control/analytics\_simulator.py        |      256 |        2 |     99% |   93, 126 |
| custom\_components/roommind/control/direct\_valve.py               |      215 |        0 |    100% |           |
| custom\_components/roommind/control/mpc\_controller.py             |     1842 |       53 |     97% |330, 464-465, 471-472, 484-494, 1047-1049, 1160-1167, 1204-1206, 1261-1262, 1285, 1550, 2472, 2712, 2715, 2835-2837, 2863-2865, 2867-2878, 2907, 3022, 3108-3110, 3207-3209, 3236-3238, 3802, 3823, 3958, 3960, 3971, 3973, 3978, 3983, 4005, 4007 |
| custom\_components/roommind/control/mpc\_optimizer.py              |      509 |        2 |     99% |  764, 875 |
| custom\_components/roommind/control/residual\_heat.py              |       61 |        0 |    100% |           |
| custom\_components/roommind/control/solar.py                       |       83 |        1 |     99% |        75 |
| custom\_components/roommind/control/thermal\_model.py              |      574 |        2 |     99% | 531, 1345 |
| custom\_components/roommind/coordinator.py                         |     2057 |       40 |     98% |347-348, 739-740, 1076, 1855-1856, 1866, 1868, 2564, 2636, 2669-2670, 2721, 2940, 3170-3173, 3806, 3815, 3837, 3845, 3851, 4042, 4047-4052, 4056, 4084, 4321, 4357-4358, 4452-4453, 4472, 4523-4524, 4543-4548, 4565-4566 |
| custom\_components/roommind/deprecation.py                         |       56 |        0 |    100% |           |
| custom\_components/roommind/diagnostics.py                         |      253 |        0 |    100% |           |
| custom\_components/roommind/managers/\_\_init\_\_.py               |        0 |        0 |    100% |           |
| custom\_components/roommind/managers/ac\_coil\_dry\_manager.py     |      253 |        0 |    100% |           |
| custom\_components/roommind/managers/ac\_dry\_manager.py           |      206 |        0 |    100% |           |
| custom\_components/roommind/managers/air\_quality\_manager.py      |      148 |        0 |    100% |           |
| custom\_components/roommind/managers/battery\_manager.py           |      191 |        0 |    100% |           |
| custom\_components/roommind/managers/boost\_limit\_tracker.py      |      144 |        0 |    100% |           |
| custom\_components/roommind/managers/compressor\_group\_manager.py |      326 |        3 |     99% |171, 334, 424 |
| custom\_components/roommind/managers/cover\_manager.py             |      227 |        0 |    100% |           |
| custom\_components/roommind/managers/cover\_orchestrator.py        |      302 |        1 |     99% |       218 |
| custom\_components/roommind/managers/device\_setpoint\_tracker.py  |      195 |        0 |    100% |           |
| custom\_components/roommind/managers/ekf\_training\_manager.py     |       71 |        0 |    100% |           |
| custom\_components/roommind/managers/head\_offset\_tracker.py      |       67 |        2 |     97% |    97, 99 |
| custom\_components/roommind/managers/heat\_source\_orchestrator.py |      126 |        1 |     99% |        69 |
| custom\_components/roommind/managers/humidity\_manager.py          |       97 |        0 |    100% |           |
| custom\_components/roommind/managers/mold\_manager.py              |      115 |        0 |    100% |           |
| custom\_components/roommind/managers/price\_manager.py             |       87 |        0 |    100% |           |
| custom\_components/roommind/managers/recent\_temps.py              |       66 |        0 |    100% |           |
| custom\_components/roommind/managers/residual\_heat\_tracker.py    |      202 |        4 |     98% |150, 153, 222-223 |
| custom\_components/roommind/managers/room\_fan\_manager.py         |       56 |        0 |    100% |           |
| custom\_components/roommind/managers/setback\_limit\_tracker.py    |      144 |        1 |     99% |       216 |
| custom\_components/roommind/managers/solar\_sensor\_manager.py     |      285 |        1 |     99% |       347 |
| custom\_components/roommind/managers/valve\_manager.py             |      110 |        0 |    100% |           |
| custom\_components/roommind/managers/weather\_manager.py           |       59 |        0 |    100% |           |
| custom\_components/roommind/managers/window\_manager.py            |       93 |        0 |    100% |           |
| custom\_components/roommind/repairs.py                             |       15 |        0 |    100% |           |
| custom\_components/roommind/sensor.py                              |       56 |        0 |    100% |           |
| custom\_components/roommind/services/\_\_init\_\_.py               |        0 |        0 |    100% |           |
| custom\_components/roommind/services/analytics\_service.py         |      232 |        0 |    100% |           |
| custom\_components/roommind/services/analytics\_stats.py           |      205 |        4 |     98% |80, 109, 117, 159 |
| custom\_components/roommind/services/model\_backtest.py            |       77 |        0 |    100% |           |
| custom\_components/roommind/store.py                               |      186 |        0 |    100% |           |
| custom\_components/roommind/switch.py                              |      114 |        0 |    100% |           |
| custom\_components/roommind/utils/\_\_init\_\_.py                  |        0 |        0 |    100% |           |
| custom\_components/roommind/utils/area\_utils.py                   |       36 |        0 |    100% |           |
| custom\_components/roommind/utils/device\_utils.py                 |      240 |        0 |    100% |           |
| custom\_components/roommind/utils/history\_store.py                |      186 |        2 |     99% |   100-101 |
| custom\_components/roommind/utils/mold\_utils.py                   |       34 |        0 |    100% |           |
| custom\_components/roommind/utils/notification\_utils.py           |      128 |        0 |    100% |           |
| custom\_components/roommind/utils/presence\_utils.py               |       59 |        0 |    100% |           |
| custom\_components/roommind/utils/price\_utils.py                  |      201 |        2 |     99% |   90, 176 |
| custom\_components/roommind/utils/schedule\_utils.py               |      348 |        3 |     99% |   538-540 |
| custom\_components/roommind/utils/sensor\_utils.py                 |       29 |        1 |     97% |        25 |
| custom\_components/roommind/utils/temp\_utils.py                   |       26 |        0 |    100% |           |
| custom\_components/roommind/websocket\_api.py                      |      411 |        3 |     99% |861, 1121-1126 |
| **TOTAL**                                                          | **13084** |  **223** | **98%** |           |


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