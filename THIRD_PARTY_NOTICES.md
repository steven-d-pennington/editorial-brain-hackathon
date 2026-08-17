# Third-party notices

Editorial Brain is licensed under the MIT License. That license does not replace the licenses of
third-party packages used by or distributed with the project.

The Python 3.12 Lambda package built from `src/requirements.txt` contains:

| Package | Version | License | Upstream |
|---|---:|---|---|
| psycopg | 3.2.3 | GNU Lesser General Public License v3 | https://github.com/psycopg/psycopg |
| psycopg-binary | 3.2.3 | GNU Lesser General Public License v3 | https://github.com/psycopg/psycopg |
| typing_extensions | 4.15.0 | PSF-2.0 | https://github.com/python/typing_extensions |
| tzdata | 2026.3 | Apache-2.0 and the IANA Time Zone Database terms included by the package | https://github.com/python/tzdata |

The built artifact retains the license files supplied in each package's `.dist-info` directory.
Development-only tools declared in `src/requirements-dev.txt`, including Boto3, cfn-lint, pytest,
and Pillow, are not vendored into the Lambda package.
