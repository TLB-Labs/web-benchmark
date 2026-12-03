FROM python:3.14.10-slim-trixie
RUN pip install --no-cache-dir Django==6.1.3 'psycopg[binary]==3.3.9' fastapi==0.165.0 sqlmodel==0.0.50 SQLAlchemy==2.1.9 alembic==1.20.1
