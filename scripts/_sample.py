import sys; sys.path[:0]=['.','tests']
from test_efrag_export import VALUES
from app.services import efrag_template as et
open('/tmp/export.xlsx','wb').write(et.fill(et.TEMPLATE, et.build_plan(VALUES,'Bakkerij De Zon',2025).cells))
