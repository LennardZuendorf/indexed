# Customer import diagnostics

MongoDB E11000 means two customer import rows resolve to the same external ID in the unique customer index. Deduplicate the batch by tenant and external ID before attempting a replay.
