# Trusted local delivery

The application owns the approved contract, registered callbacks, authoritative source reader, permitted destination and operating-system access controls. A producer supplies a dictionary of direct output filenames and immutable bytes. Do not accept a producer-selected reader, Python callback, path, policy or decision as authority. The CLI can evaluate evidence offline. Only a live host that ran its own checks can publish its accepted snapshot.

## Decisions before work

Apply explicit requests and previously approved project rules. The application must identify and collect ambiguities that affect the outcome, conflicting instructions and new business thresholds before production. Pass their questions as `pending`. A nonempty collection raises `ApprovalRequired` with a deduplicated `questions` tuple for one review. Resolve the questions through the responsible authority, record the approved rules and construct a new host. This API cannot infer intent from natural language.

```python
from genesis_guardian.host import Host

host = Host(
    contract, registry,
    source_reader=read_approved_bytes,
    contract_reader=read_current_contract,
    source_lock=shared_lock,
    staging_root=private_directory,
    pending=open_questions,
)
report = host.verify(files, run_id="order-18")
receipt = host.deliver(files, destination, run_id=report["run_id"])
```

Here `source_reader()` returns a fresh dictionary of logical source names and bytes. The optional `contract_reader()` returns the current authorized contract. Without it the copied contract remains authoritative for this host's lifetime. Discard that host on policy changes. The registry maps each approved (verifier, version) tuple to a trusted function taking `(requirement, files, sources, run_id)`. It must return only `status`, `observed`, `reason`, `location` and `limitations`. The host supplies the identity and binding. Registered functions are trusted application code and must do their own comparisons. Malformed observations and callback exceptions become errors for the affected requirement.

A fresh verification revokes any earlier grant, even if validation or the source reader raises. A non-acceptance never grants delivery. Keep the report and delivery receipt separately in the application's private record. A failed I/O attempt may retain `verdict="ACCEPT"` with `delivered=False`. Show both outcomes. A run, input or policy mismatch returns `STALE` and revokes the grant. An unreadable source at the final check blocks delivery and requires new verification.

## One authorized correction

```python
report, final_files = host.verify_with_repair(
    files, run_id="order-19",
    allowed={"bulk-cache"}, protected={"quote.pdf"},
    repair=regenerate_known_cache,
)
receipt = host.deliver(final_files, destination, run_id=report["run_id"])
```

The application grants permission only for deterministic technical requirements. Separate these from any price, scope, authorization or policy decisions. The trusted repair callback receives copies of the output mapping and first report and returns a new mapping. It must limit edits within each revisable file to authorized fields. The domain verifiers must cover those fields, totals, membership and protected semantics. The host also enforces byte equality for whole files named in `protected`.

A repair runs once per invocation only on a rejection with a complete file list and exclusively allowlisted failures among mandatory checks. An unresolved mandatory check prevents it. After repair all checks run again with a fresh snapshot and a run ID suffixed by `-repair`. The new report contains the first report in `repair_history`. A failed second check ends the attempt. Callback exceptions, invalid output types or protected-file changes raise without a grant. The calling workflow must not loop this operation or silently restart a failed job.

## Publication boundary

* Use Linux with libc and a local filesystem supporting `renameat2(RENAME_NOREPLACE)`. Create the destination's parent beforehand. An existing destination, including an empty directory or dangling link, is never replaced. A failed rename has no copy fallback.
* Use trusted, stable path ancestors. The application must exclude producer and recipient writes to parent directories and restrict traversal to authorized readers. Supply an owner-only staging directory (0700) on the destination filesystem. If omitted, the destination parent itself must be owner-only. A separate private staging directory allows the destination parent to be searchable by recipients.
* The host writes only the accepted byte snapshot inside a temporary 0700 directory, flushes and syncs the files and compares the staged content. The published directory uses 0755 and files use 0644 so authorized readers can read through the access-controlled parent. Never expose this parent generally. A private directory does not isolate another process with the host's own user ID or elevated privileges.
* Calls on a single host are serialized within its creating process. A successful publication consumes its grant. An ordinary staging or rename error can be retried with the same grant and inputs. The trusted application controls retries and destination choice. Different hosts racing for one absent target rely on the kernel's atomic collision check.
* When sources, policy or candidate mappings can change, every writer must cooperate with the same reusable `source_lock` context manager. The host holds it across the final reread and atomic rename. Reader callbacks must work under that lock. With no lock, use immutable inputs or exclude concurrent writers externally. A byte comparison alone cannot exclude changes after a read or detect an intervening change that was reverted.
* Ordinary failures clean temporary state. A killed process can leave private staging debris. Reconcile the destination and recorded hashes on recovery, then verify again before retrying. Publication is atomic for visibility. There is no durable cross-process authorization ledger, power-loss guarantee or external delivery service.
