"""Well-known measurement kinds.

A kind is just a string: the device may send any kind it wants and it will be stored
as-is. These constants only exist so that the code referring to known kinds does not
rely on string literals scattered around.
"""

# Raw kinds, as sent by the device.
HEART_RATE = "heart_rate"
SPO2 = "spo2"
BREATHING_RATE = "breathing_rate"
SWEAT = "sweat"
GSR = "gsr"
OXIMETER_RAW = "oximeter_raw"
"""Every sample of the oximeter's photodiodes (50 per second): stored, but too much to chart."""
BULK_KINDS = frozenset({OXIMETER_RAW})
# Not measurements: what a device says about its own state (text fields), for the interface.
OXIMETER_STATUS = "oximeter_status"

# Processed kinds, produced by processors.
HEART_RATE_STATS = "heart_rate_stats"
SPO2_STATS = "spo2_stats"
GSR_CONDUCTANCE = "gsr_conductance"
GSR_LEVEL = "gsr_level"
GSR_VARIATION = "gsr_variation"
