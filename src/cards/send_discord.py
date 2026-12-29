"""Post a TTFLab card to a Discord channel through a webhook.

The webhook URL is a secret: anyone who has it can post in the channel. It must
never be logged, and the text of requests exceptions contains it.
"""

import json
import logging
import pathlib

import requests

logger = logging.getLogger(__name__)


def send_card(png: pathlib.Path, message: str, alt: str, url: str) -> bool:
    """Post one image.

    Args:
        png: Image file.
        message: Text above the image.
        alt: Description of the image, for screen readers.
        url: Webhook URL.

    Returns:
        bool: False if the post failed.
    """
    payload = {
        "content": message[:2000],  # Discord's limits
        "allowed_mentions": {"parse": []},  # never ping anyone by accident
        "attachments": [{"id": 0, "filename": png.name, "description": alt[:1024]}],
    }
    try:
        with png.open("rb") as image:
            response = requests.post(
                url,
                params={"wait": "true"},  # get an error back if the post fails
                data={"payload_json": json.dumps(payload)},
                files={"files[0]": (png.name, image, "image/png")},
                timeout=30,
            )
    except Exception as exc:
        # Only the type, and no traceback: the text contains the URL
        logger.error("Card not sent: %s", type(exc).__name__)
        return False
    if not response.ok:
        logger.error("Card not sent: HTTP %s", response.status_code)
        return False
    logger.info("Card sent: %s", png.name)
    return True
