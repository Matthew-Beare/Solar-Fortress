# Build and deployment boundaries

This source preview is not an installer. The generated tree is an intermediate source artifact, not a production filesystem layout. Edge startup scripts retain their original Venus OS paths; server workers retain their original service interfaces after profile rendering. Packaging must explicitly map these paths, install dependencies, load the generated network environment, validate the configuration, and stage an atomic rollback before any activation.

Use independent Edge and Server version tags and immutable artifact hashes. The shared protocol is copied from one source during packaging. Changes to either component or the protocol require offline compatibility tests; any electrical change requires supervised commissioning and restoration tests.

Keep private profiles, secrets, live configuration, raw recovery manifests and telemetry out of public Git. Do not publish private repository history. Use actual screenshots only after reviewing location, account, network and equipment identifiers.
