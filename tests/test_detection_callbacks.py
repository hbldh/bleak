from bleak.backends.scanner import BaseBleakScanner


class _Scanner(BaseBleakScanner):
    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass


def test_callback_can_unregister_itself() -> None:
    scanner = _Scanner(None, None)
    calls: list[str] = []

    def once(device, adv) -> None:
        calls.append("once")
        remove()

    def other(device, adv) -> None:
        calls.append("other")

    remove = scanner.register_detection_callback(once)
    scanner.register_detection_callback(other)

    scanner.call_detection_callbacks(None, None)  # type: ignore[arg-type]
    scanner.call_detection_callbacks(None, None)  # type: ignore[arg-type]

    assert calls == ["once", "other", "other"]


def test_callback_can_register_another_callback() -> None:
    scanner = _Scanner(None, None)
    calls: list[str] = []

    def late(device, adv) -> None:
        calls.append("late")

    def first(device, adv) -> None:
        calls.append("first")
        scanner.register_detection_callback(late)

    scanner.register_detection_callback(first)
    scanner.call_detection_callbacks(None, None)  # type: ignore[arg-type]

    assert calls == ["first"]
