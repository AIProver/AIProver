import os
import tempfile

# macOS reaches its folder for temporary files through a link, whereas the program compares resolved paths.
tempfile.tempdir = os.path.realpath(tempfile.gettempdir())
