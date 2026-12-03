import sys
sys.path.insert(0, '/usr/local/lib/python%d.%d/site-packages' % sys.version_info[:2])
sys.path.insert(0, '/workspace/app')

import os
# Change working directory so relative paths (and template lookup) work again
os.chdir(os.path.dirname(__file__))

from myapp import app as application