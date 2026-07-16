"""Terminal QR output used by zero-setup phone clients."""

from __future__ import annotations


def print_terminal_qr(url: str, *, label: str) -> None:
    import qrcode

    code = qrcode.QRCode(border=2)
    code.add_data(url)
    code.make(fit=True)
    black = "\033[40m  \033[0m"
    white = "\033[47m  \033[0m"
    print(f"\nScan this QR code with {label}:")
    for row in code.get_matrix():
        print("".join(black if cell else white for cell in row))
    print(f"{url}\n")
