# Protected fleet reader

Run from an independently reviewed installation. The pilot command uses v0.2.0 and local Git objects, a disposable public key and an explicit consumer pin. Install the platform-policies requirements and Helm 3.19.4. Keep platform-policies, platform-config, platform-domains and platform-management in sibling trusted checkouts. From the implementation workspace run

```sh
HELM="$PWD/tools/helm" python3 -I -B platform-config/fleet/enforcement/pilot.py
HELM="$PWD/tools/helm" python3 -B -m unittest discover -s platform-config/fleet/enforcement -p test_comparison.py -v
```

The first command checks the assessment manifest checksum and repository revisions, re-renders the original chart twice and builds each selected Kustomize overlay. It compares staging with the saved development revision and keeps the separately signed build unselected. Each comparison also rejects the other build's digest as evidence for the selected workload. The historical source IDs identify inputs only. They confer no trust. Synthetic project placement means this render digest is unsuitable for a live target.

For new releases, use a base-controlled runner with read permissions only. Run the existing render and refuse job independently. Feed independently rendered child and workload objects to comparison.normalize along with the reviewed change and source. Resolve registration from the ledger with registry.ownership.resolve. Read policy pins outside both PR trees. Compute comparison.classify from the verified base diff for both children, including rendered resource changes. Pass authenticated checks, reviews and proof to comparison.compare. An unknown path holds the request for classification. Store the report in security custody by evaluation ID. The proposal provides no executable code to the reader. Do not run a proposed checkout in a trusted job.

The local reports leave branch settings, legacy checks, pilot selection and production enrollment unchanged. Installation as a required hosted check depends on the enterprise review, evidence and trust handoff.

The isolated job reads only JSON from standard input. Run `python3 -I -B report.py --help` for the required protected arguments. The caller supplies the verified UTC time, disposable package, key and digest, and observations from a separate reader. In each child, provide objects and workloads with selection and manifests. Observations include the final change, changedPaths and children with before, expectedSelections, beforeManifests, bindings and evidence. Index the last three fields by domain/name. Each evidence row supplies source, normalized facts and an optional verified exception. See test_comparison.py for an isolated invocation. Both child renders are required. A missing binding or proof produces a hold. No credential or external endpoint is used. No decision returned by this test reader is binding.

Supply the protected child render in `before` and each workload's previous rendered objects in `beforeManifests`. Use an explicit empty array for an established first deployment. An absent baseline or an unknown changed resource makes classification unresolved. The report lists shared chart risks under `risks` and effective risks for each selection under `workloadRisks`. Service, port, identity, credential and Pod security changes receive conservative review. Updating the application image alone leaves the workload privilege classification unchanged. Existing render and refusal checks still apply.

## Check effective admission before activation

Use `readiness.probe` with a trusted server dry-run adapter bound to the
intended cluster. Pass two representations of the same resource identity,
one valid and one with just the prohibited field changed. Pass the expected
policy name, its exact denial message, the reviewed fleet revision and target
environment separately. The adapter accepts the manifest and remaining time
budget, enforces that timeout and returns a text subprocess result. It never
persists either object. A successful probe requires two consecutive paired
results from the intended policy and binding. An unrelated RBAC denial,
connection error, identity mismatch, expired timeout or invalid positive
control stops activation. Type-check status alone can precede enforcement.

Send the receipt and its digest to independent audit storage. Run it again
after each policy or binding change. Verify the receipt against the target,
expected probe inputs and fresh authenticated observations before activation.
A single client sampling a clustered API cannot prove every replica has
converged.

## Evidence boundaries

The protected consumer receives an installed policy package, approved key directory, current package digest, observation digest, target fingerprint and revocation records through its security-controlled configuration. Never read those files from an application checkout. Authenticate the reader that joins the Git host's final checks, effective reviews and current team mappings to the trusted registry. Only the protected reader can normalize these assertions. The integration exercises generate independent disposable keys and deliberately erase any pre-filled provenance before checking the builder.

An admission policy object may exist before the API server enforces it. Before relying on new bindings, run readiness.probe with the exact server-side dry-run client for that child, the accepted manifest, a single forbidden change and the expected policy name and message. Require two consecutive matches. A denied request due to unrelated permissions, timeout or schema errors fails readiness. Keep dependent workloads off the new target until the receipt is current and re-check on each change. The local exercise in tools/ownership-kind.py uses an isolated client, a temporary cluster and synthetic credentials.

## Promotion and independent admission

Run the regression suite in the local implementation workspace. The cross-repository tests read the synthetic build receipts and protected reader examples. Keep fixtures and test keys out of any deployed service. The reference consumer explicitly rejects disposable package trust in operational mode.

- gate.authorize evaluates the fresh policy package, signed observation and reviews, exact render, registry identity, independently signed build record and digest-bound scan. Re-run after merge. An allow is consumed for one target only.
- gate.admit repeats verification locally for each AdmissionReview. It compares the requested object with the reviewed render and verifies controller identity for generated resources. The isolated TLS listener in serve.py supports a security-installed catalog indexed by namespace/workload. Install the code and imports with a read-only filesystem, restrict network ingress to the API server and configure independent protected audit storage before any shared use. The local listener records only bounded decision metadata. It demonstrates integration with a real API using test trust. It has no production key, enterprise authentication or live registration.
- webhook.registration renders a fail-closed configuration scoped to one workload namespace. A separate inventory in component_inventory.py checks selected platform dependencies against reviewed component pins. An application cannot claim that inventory as an exception. Changes to platform components require independent verification and a complete inventory before activation.
- rollout.activate and observe produce a trial state from signed readbacks. Require both trusted checks, current review, a fresh matched denial probe, both signed releases, an unchanged second child, a delivery receipt and acknowledgement. The receipt issuer and allowed check issuers come from outside the request. No API changes or production transitions exist in this code.
- eligibility.candidate simulates the post-cutover restricted publication gate. The workflow still blocks unscored and high findings. eligibility.deploy evaluates current rules, including deadlines, without treating a future due date as authorization. closure.assess checks an individual running target against tested repair evidence, the current scan and authenticated observations of all desired replicas. A failed or reverted rollout must remain open.

Use the Kubernetes server's defaulted render as the reference. Normalization excludes generated identity metadata for managed child objects. Keep the child-local trust snapshot fresh and replace it atomically. Unknown targets, expired snapshots, extra containers, unexpected credentials, failure of the receiver or loss of evidence stop new requests. Existing workloads are preserved. Pending validation includes provider-specific mutations, controller identities on actual managed clusters, admission availability and latency, multi-replica verifier rollout, immutable distribution of approved state, and supervised renewal of approvals. Never infer those assurances from a local response.

## Reassessment and rollout evidence

A supplemental scan uses the same manifest. Store the scanner public key and the active receipt body digest in the protected catalog as `scannerKey` and `scanPin`. Supply the signed `deployment-scan` envelope in `packet.rescan`. Bind the normalized observation, original scan, inventory, signed build and release target with `evaluator.decision.rescan_subject`. The scanner key must be distinct from the builder, reader, packager and reviewers. Replace the observation and scan pin atomically. Missing active scans hold. Signature or subject mismatches deny. Use the same path during scheduled checks. The original signed build stays intact. Keeping current pins and enforcing a reliable feed remain installation responsibilities.

Trial activation now commits to both complete input sets, both child chart pins and the exact reader identity. The development observation records its build identity and source. Staging must present that same selection with a new environment-specific evaluation and signed admission probe. A replay, changed activation input or substituted observation key stops progression. The trial tracks only closed test installations. Check the separate platform component inventory, managed defaults, service availability and protected distribution independently before any hosted integration.

Controller-generated Pod labels and annotations must agree with the reviewed template. ReplicaSets must also preserve its selector and stay within the reviewed replica count. A generated Job selector is acceptable only when its controller label matches the actual Job UID. Keep generated IDs out of the protected reference. Validate the server defaults for each child before rollout.
