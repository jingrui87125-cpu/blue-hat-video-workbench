"""Approved 9:16 guides, measured from the user's 758 × 1342 frame."""
FRAME_WIDTH, FRAME_HEIGHT = 1080, 1920
GUIDES_VERSION = "double-frame-758x1342"
# Interior coordinates. The photographed lines are at x=36,74,681,719 and y=63,131,1210,1277.
ACTION = (52, 91, 1024, 1827)
TEXT = (106, 188, 970, 1731)
TEXT_WIDTH = TEXT[2] - TEXT[0]
ACTION_CENTERED_WIDTH = 2 * min(FRAME_WIDTH / 2 - ACTION[0], ACTION[2] - FRAME_WIDTH / 2)
PICTURE_BOTTOM = 848  # Top half ends above the series' spoken-word subtitles.
