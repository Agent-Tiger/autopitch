-- A third kind of runner: the visitor's own computer. Kept in its own migration
-- because a new enum value cannot be used in the transaction that adds it.
alter type public.run_runner add value if not exists 'personal';
