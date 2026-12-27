# extensions.py
# Shared Flask extensions (avoids circular imports).

from flask_wtf.csrf import CSRFProtect
from flask_caching import Cache
from flask_compress import Compress

csrf = CSRFProtect()
cache = Cache(config={
    "CACHE_TYPE": "SimpleCache",
    "CACHE_DEFAULT_TIMEOUT": 60,
})
compress = Compress()