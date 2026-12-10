"""Shared P-384 owner for the PostgreSQL allocation contracts."""
import base64

from cryptography.hazmat.primitives.asymmetric import ec


def allocation_owner():
    point = ec.derive_private_key(7, ec.SECP384R1()).public_key().public_numbers()
    coordinates = [value.to_bytes(48) for value in (point.x, point.y)]
    principal = ".".join(base64.urlsafe_b64encode(value).rstrip(b"=").decode() for value in coordinates)
    return principal, b"".join(coordinates).hex()
