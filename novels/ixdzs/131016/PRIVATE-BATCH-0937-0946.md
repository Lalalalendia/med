# IXDZS 131016: chapters 937–946, private plain ZIP

The operator's collection permission was recorded on 2026-12-10 in
novels/ixdzs/131016/README.md. This dedicated workflow does not invoke the
previous RSA/AES exporter. It starts at physical page 948 and verifies printed
chapter numbers and hashes. The ordinary ZIP contains TXT, HTML, and a manifest
and is checked before delivery.

Private delivery requires repository Actions secrets MED_SOURCE_DRIVE_ACCESS_TOKEN
(a short-lived OAuth access token with authorized Drive file access) and
MED_SOURCE_DRIVE_FOLDER_ID (a writable, non-shared My Drive folder).
Configure these privately in the repository settings; never paste credentials
into source or chat. Without both, the job is metadata-only and explicitly
reports the missing destination. No chapter text is committed or included
in public artifacts. An upload counts as complete only after Drive readback
verifies the file size, SHA-256, folder, and non-shared state.
