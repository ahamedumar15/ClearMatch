"""Graph intelligence: how a designated person connects to customers, companies, accounts and transactions.

schema    typed nodes, edges and evidence, validation, and the SQLite tables
store     persistence: idempotent upserts, change log, ordered events
demo      the synthetic corporate-registry and account fixture
analysis  bounded traversal, paths, ownership chains, signals
service   the hooks the designation pipeline and the officer workflow call
payload   bounded, KYC-free payloads for the browser

Nothing here freezes an account or changes a screening decision. Findings go to a named officer.
"""
