import time

_t = time.time()
from resources.lib import router  # noqa: E402

router.run(t_import=time.time() - _t)
