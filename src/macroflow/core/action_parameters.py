"""Action configuration shared by authoring and runtime, without runtime imports."""

FIRE_MODES = (('hold', '长按攻击'), ('tap', '点射'), ('burst', '连射'))
AIM_TARGETS = (('head', '头部'), ('center', '身体'), ('feet', '脚部'))
DEFAULT_FIRE_MODE = 'hold'
DEFAULT_TARGET = 'feet'
DEFAULT_SECONDS = 0
DEFAULT_SKILL = False
DEFAULT_HOLD_UNTIL_SETTLE = True
DEFAULT_HOLD_MS = 120
DEFAULT_INTERVAL_MS = 160

DEFAULT_COMBO_COOLDOWN_MS = 20_000

CREATE_AND_JOIN_ROOM = 'ssjj_create_and_join_room'
CHALLENGE_AIM = 'ssjj_challenge_aim'
CHALLENGE_ACTIONS = (CREATE_AND_JOIN_ROOM, CHALLENGE_AIM)

SSJJ_ACCOUNT_LOGIN = "ssjj_account_login"

COORDINATE_DECIMALS = 2
NAVIGATION_ENGAGE_DISTANCE = 300
NAVIGATION_AIM_DISTANCE = 8000
NAVIGATION_CORRIDOR_TOLERANCE = 65
NAVIGATION_AIM_TARGETS = (('head', '头部'), ('body', '身体'), ('feet', '脚部'))
NAVIGATION_ALGORITHMS = (('dijkstra', 'Dijkstra'), ('astar', 'A*'))


ROUTE_SLOT_1 = 1
ROUTE_SLOT_2 = 2
ROUTE_SLOT_LABELS = {ROUTE_SLOT_1: '路线1', ROUTE_SLOT_2: '路线2'}
ROUTE_SLOTS = tuple(ROUTE_SLOT_LABELS)

ZOMBIE_MAP_ID = 47

# Source sequence names accepted by ZeusTool screen-preset imports.
SCREEN_SEQUENCES = ('extern', 'exitteam', 'grouppos', 'gblextern')
