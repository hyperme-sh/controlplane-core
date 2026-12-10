import pytest


@pytest.fixture
def legacy_allocation_owner():
    import base64
    from cryptography.hazmat.primitives.asymmetric import ec

    point = ec.derive_private_key(7, ec.SECP256R1()).public_key().public_numbers()
    coordinates = (point.x.to_bytes(32), point.y.to_bytes(32))
    owner = ".".join(base64.urlsafe_b64encode(value).rstrip(b"=").decode() for value in coordinates)
    return owner, b"".join(coordinates).hex()
