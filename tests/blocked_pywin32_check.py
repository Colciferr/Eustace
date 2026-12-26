"""Run by the checks on an account that is denied pywin32's compiled files: python tests/blocked_pywin32_check.py

Fails unless pywin32 is refused there and Eustace reaches other programs' objects all the same (toolset.com)."""
import sys


def main() -> int:
    sys.argv = sys.argv[:1]
    import cli  # noqa: F401
    from eustace import toolset
    try:
        import win32com.client  # noqa: F401
        print("pywin32 still loads; this check would test nothing.")
        return 1
    except ImportError as e:
        print(f"pywin32 is refused, as on a PC that loads only signed files: {e}")
    client = toolset.com.client("Outlook support")
    if client is not toolset.com.BUILT_IN:
        print(f"Not the built-in way: {client!r}")
        return 1
    made = client.Dispatch("Scripting.Dictionary")
    made.Add("a", ["x", 2])
    if (made.Count, made.Item("a"), [key for key in made]) != (1, ("x", 2), ["a"]):
        print("A built-in object did not do as asked.")
        return 1
    toolset.com.co_initialize()
    print(f"The default printer, read without pywin32: {toolset.com.default_printer()!r}")
    # No Outlook here. What an Outlook tool says must now be about Outlook, not about a library that will not load.
    try:
        toolset.outlook._get_outlook_ns()
        print("Outlook answered on a machine that has none.")
        return 1
    except RuntimeError as e:
        print(f"An Outlook tool here says: {e}")
        if "could not load" in str(e) or "Outlook.Application is not installed on this PC" not in str(e):
            return 1
    print("Other programs' objects are reached without pywin32.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
