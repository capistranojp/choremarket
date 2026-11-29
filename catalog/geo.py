from math import asin, cos, radians, sin, sqrt


def distance_km(lat1, lng1, lat2, lng2):
    """Great-circle (haversine) distance in kilometres."""
    a = sin(radians(lat2 - lat1) / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(radians(lng2 - lng1) / 2) ** 2
    return 2 * 6371 * asin(sqrt(a))
