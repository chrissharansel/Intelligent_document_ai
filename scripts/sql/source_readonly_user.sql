-- =============================================================================
-- OPTIONAL, run by a DBA on the SOURCE database (never by the application).
-- Creates a dedicated SELECT-only account for the copilot. The application
-- additionally enforces read-only access itself (SQL guard + SET TRANSACTION READ ONLY).
-- Adjust the owner/table names to your repository (example: PMS_LIVE).
-- =============================================================================

CREATE USER copilot_reader IDENTIFIED BY "Change_Me_Strong_Pwd_1";
GRANT CREATE SESSION TO copilot_reader;

GRANT SELECT ON PMS_LIVE.DOY_PMS_REUSABLE_COMPONENTS TO copilot_reader;
GRANT SELECT ON PMS_LIVE.DOY_PMS_REUSABLE_COMP_DET   TO copilot_reader;

-- No INSERT/UPDATE/DELETE/EXECUTE grants, no quota, no CREATE privileges.
-- Then set SOURCE_DB_USER=copilot_reader and SOURCE_DB_SCHEMA=PMS_LIVE in backend/.env
