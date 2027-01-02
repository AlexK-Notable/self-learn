"""Both import paths refer to the same opener, deadline clock and socket code."""

import sys

from model_routing import transport
from model_routing.transport import Reply, Stream, open_response, send

sys.modules[__name__] = transport
