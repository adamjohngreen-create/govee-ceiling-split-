"""Constants for Govee Ceiling Split."""

DOMAIN = "govee_ceiling_split"
BUILT_IN_DOMAIN = "govee_light_local"

CONF_FINGERPRINT = "fingerprint"
CONF_CLOUD_DEVICE = "cloud_device"
CONF_SEGMENTS = "segments"
CONF_CURVE = "fade_curve"
CONF_STEP = "fade_step_ms"
CONF_RING_DIMS = "ring_dims"

# 1 is even to a meter, 2 is close to even to the eye. The light only knows whole
# percents, so a high curve lingers on the few visible steps at the dim end.
DEFAULT_CURVE = 1.4
DEFAULT_STEP = 40

SUPPORTED_SKU = "H60A1"

MIN_KELVIN = 2700  # hardware 1.04.03 stays at 2700 when asked for less
MAX_KELVIN = 6500
