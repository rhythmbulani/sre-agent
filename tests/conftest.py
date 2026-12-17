import os

# Service modules read CONFIG_DIR at import time. Point it somewhere harmless so
# importing them in unit tests never touches a real /config.
os.environ.setdefault("CONFIG_DIR", "/nonexistent-sre-demo-config")
