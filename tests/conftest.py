import io
from unittest.mock import patch

import pytest
from PIL import Image

pytest_plugins = "pytest_homeassistant_custom_component"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


def jpeg(color=(200, 200, 200), box=None):
    img = Image.new("RGB", (320, 240), color)
    if box:
        for x in range(box[0], box[2]):
            for y in range(box[1], box[3]):
                img.putpixel((x, y), (30, 30, 30))
    out = io.BytesIO()
    img.save(out, format="JPEG")
    return out.getvalue()


class FakeImage:
    def __init__(self, content):
        self.content = content
        self.content_type = "image/jpeg"


@pytest.fixture
def camera_image():
    state = {"img": jpeg()}

    async def get(hass, entity_id, timeout=10, width=None, height=None):
        return FakeImage(state["img"])

    with patch("homeassistant.components.camera.async_get_image", side_effect=get):
        yield state
