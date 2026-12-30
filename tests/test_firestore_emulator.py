import pytest
from google.cloud import firestore

pytestmark = pytest.mark.emulator


def test_write_and_read(firestore_client: firestore.Client) -> None:
    document = firestore_client.collection("test").document("a")
    document.set({"value": 1})

    assert document.get().to_dict() == {"value": 1}


def test_data_is_cleared(firestore_client: firestore.Client) -> None:
    assert not firestore_client.collection("test").document("a").get().exists
