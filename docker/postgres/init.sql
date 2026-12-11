-- Tables live in the llm_gateway schema (alembic.ini: version_table_schema)
CREATE SCHEMA IF NOT EXISTS llm_gateway AUTHORIZATION gateway;
ALTER ROLE gateway SET search_path TO llm_gateway, public;
