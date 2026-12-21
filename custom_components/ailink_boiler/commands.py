"""壁挂炉控制指令封装：invokeMethod 下发 + 乐观刷新。

指令下发后设备上报有延迟，这里统一用「先按目标值显示 → 8 秒和 20 秒各刷新一次」
的方式，避免界面在几十秒内显示旧状态。
"""

from __future__ import annotations

import json
from typing import Any

from homeassistant.helpers.event import async_call_later

from .const import PATH_INVOKE

PRODUCT_TYPE = "24"


async def async_invoke(
    api: Any,
    device_id: str,
    device_model: str,
    identifier: str,
    input_data: dict[str, str],
) -> dict[str, Any]:
    """调用 /device/invokeMethod 下发一条指令。"""
    service = {
        "profile": {
            "deviceId": device_id,
            "productType": PRODUCT_TYPE,
            "deviceType": device_model,
        },
        "service": {
            "identifier": identifier,
            "invokeChannel": "0",
            "inputData": input_data,
        },
    }
    payload = {
        "userId": api.user_id,
        "familyId": api.family_id,
        "deviceId": device_id,
        "commandSource": 1,
        "appSource": 2,
        "payLoad": json.dumps(service, separators=(",", ":"), ensure_ascii=False),
    }
    mobile = getattr(api, "mobile", "")
    if mobile:
        payload["currUserMobile"] = mobile
    return await api._post_json(PATH_INVOKE, payload)


async def async_invoke_first(
    api: Any,
    device_id: str,
    device_model: str,
    identifiers: tuple[str, ...],
    input_data: dict[str, str],
) -> tuple[str, dict[str, Any]]:
    """按顺序尝试多个 identifier，返回第一个被云端接受的。

    用于尚未验证过的指令：设备拒绝时云端返回非 200，不会改变设备状态。
    """
    last: dict[str, Any] = {}
    for identifier in identifiers:
        try:
            result = await async_invoke(api, device_id, device_model, identifier, input_data)
        except Exception as err:  # 云端拒绝/离线等，继续试下一个
            last = {"status": "error", "msg": str(err)}
            continue
        if str(result.get("status")) == "200":
            return identifier, result
        last = result
    return "", last


def schedule_refresh(entity: Any) -> None:
    """安排两次延迟刷新，让设备上报追上本地状态。"""
    async_call_later(entity.hass, 8, entity._async_delayed_refresh)
    async_call_later(entity.hass, 20, entity._async_delayed_refresh)
