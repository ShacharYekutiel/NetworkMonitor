"""[infra-S5] SQL Server collector code (architecture § IT.10.1). The modules of this package
except `store.py` / `ag.py` never import the database layer or the runtime; the driver
(python-tds) is imported only by `client.py`, lazily."""
