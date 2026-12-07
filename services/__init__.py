from config import ROOT_DIR as PROJECT_ROOT, STORAGE_DIR


# Keep application logging modules under services alongside Python's standard logging package.
__path__.append(str(STORAGE_DIR))
