"""Print the first port at or above the given start port that nothing is listening on (used by start.bat).

A bind test is not reliable on Windows (a second socket can bind 127.0.0.1 next to a wildcard listener),
so this checks whether a connection is accepted instead.
"""
import socket
import sys

start = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
for port in range(start, start + 100):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        if s.connect_ex(("127.0.0.1", port)) != 0:  # refused: nothing listening here
            print(port)
            break
