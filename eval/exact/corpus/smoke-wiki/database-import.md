# Database import retry

SQLSTATE 23505 means the attempted import duplicated a key protected by a unique constraint. Look up the existing row by external ID before retrying with an upsert.
