from unicodedata import normalize

from django.db.models import Func, TextField, Value
from django.db.models.functions import Trim


# The POSIX class depends on database locale. Include Unicode separators used
# in names explicitly so SQL and Python agree even under a C locale.
SPACING = "[[:space:]\x1c\x1d\x1e\x1f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+"


def normalized_query(value):
    return " ".join(normalize("NFC", value).split())


def searchable_text(expression):
    canonical = Func(expression, template="normalize(%(expressions)s, NFC)", output_field=TextField())
    return Trim(Func(canonical, Value(SPACING), Value(" "), Value("g"), function="regexp_replace", output_field=TextField()))
