-- Apply as the existing ledger table owner. Use search_path=frontend_ledger,public for the new API.
BEGIN;
CREATE SCHEMA IF NOT EXISTS frontend_ledger;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM public.accounts WHERE id = 1) THEN
        RAISE EXCEPTION 'Default account is missing';
    END IF;
    IF EXISTS (SELECT FROM public.transaction_requests) AND
       to_regclass('frontend_ledger.transaction_requests') IS NULL THEN
        RAISE EXCEPTION 'Reconcile legacy idempotency records before switching';
    END IF;
END
$$;

CREATE OR REPLACE VIEW frontend_ledger.holdings AS
SELECT * FROM public.holdings WHERE account_id = 1 WITH LOCAL CHECK OPTION;
CREATE OR REPLACE VIEW frontend_ledger.transactions AS
SELECT * FROM public.transactions WHERE account_id = 1 WITH LOCAL CHECK OPTION;
ALTER VIEW frontend_ledger.holdings ALTER COLUMN account_id SET DEFAULT 1;
ALTER VIEW frontend_ledger.transactions ALTER COLUMN account_id SET DEFAULT 1;

CREATE TABLE IF NOT EXISTS frontend_ledger.transaction_requests (
    account_id varchar(80) NOT NULL,
    request_id varchar(36) NOT NULL,
    fingerprint varchar(64) NOT NULL,
    response json,
    PRIMARY KEY (account_id, request_id)
);
COMMIT;
