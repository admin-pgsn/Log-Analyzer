"""`python -m app.cdr.provisioning` (run from backend/): provisions the CDR schemas. `--migrate d1|d3` is the child process of one migration chain."""
import sys

from app.cdr.provisioning.provision import main

sys.exit(main())
