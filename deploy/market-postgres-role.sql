\getenv market_password MARKET_DB_PASSWORD

SELECT format('CREATE ROLE tzagent_market LOGIN PASSWORD %L', :'market_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tzagent_market')
\gexec

CREATE SCHEMA IF NOT EXISTS market AUTHORIZATION tzagent_market;
ALTER SCHEMA market OWNER TO tzagent_market;
GRANT CONNECT ON DATABASE tzagent TO tzagent_market;
GRANT USAGE, CREATE ON SCHEMA market TO tzagent_market;
ALTER ROLE tzagent_market IN DATABASE tzagent SET search_path = market, public;
