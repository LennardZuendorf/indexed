"""Chargeable weight for parcels."""

VOLUMETRIC_DIVISOR = 5000
MINIMUM_CHARGEABLE_KG = 0.5


def chargeable_weight(length_cm: float, width_cm: float, height_cm: float, kg: float) -> float:
    """Return the larger of real weight and size-based weight, rounded up to 0.5 kg."""
    volumetric = length_cm * width_cm * height_cm / VOLUMETRIC_DIVISOR
    billed = max(volumetric, kg, MINIMUM_CHARGEABLE_KG)
    return -(-billed // 0.5) * 0.5
