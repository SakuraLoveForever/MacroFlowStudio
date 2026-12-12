# Native AMF dependency notices

This directory preserves the original license/copyright files for the locked Cargo dependency set, including build-time and target-specific crates. Files were copied verbatim from the matching downloaded crate packages. License identifiers below are the packages' published metadata, not a replacement for their included notices.

The published flash-lso 0.7.0 archive omits its repository-root LICENSE. Its notice was downloaded verbatim from the exact source commit recorded in that archive's `.cargo_vcs_info.json`: [0d598a1891f07d2b669f58e8b58534a5c3b408d3/LICENSE](https://github.com/ruffle-rs/rust-flash-lso/blob/0d598a1891f07d2b669f58e8b58534a5c3b408d3/LICENSE).

Source lock: `src/native/amf_tables/Cargo.lock`. The adapter reuses these crates through their public APIs; it does not vendor or patch their parser code. No game data or application binary is included here.

| Crate | License expression | Upstream |
|---|---|---|
| [darling 0.21.3](darling-0.21.3/) | MIT | https://github.com/TedDriggs/darling |
| [darling_core 0.21.3](darling_core-0.21.3/) | MIT | https://github.com/TedDriggs/darling |
| [darling_macro 0.21.3](darling_macro-0.21.3/) | MIT | https://github.com/TedDriggs/darling |
| [enumset 1.1.14](enumset-1.1.14/) | MIT/Apache-2.0 | https://github.com/Lymia/enumset |
| [enumset_derive 0.15.1](enumset_derive-0.15.1/) | MIT/Apache-2.0 | https://github.com/Lymia/enumset |
| [flash-lso 0.7.0](flash-lso-0.7.0/) | MIT | https://github.com/ruffle-rs/rust-flash-lso |
| [fnv 1.0.7](fnv-1.0.7/) | Apache-2.0 / MIT | https://github.com/servo/rust-fnv |
| [heck 0.5.0](heck-0.5.0/) | MIT OR Apache-2.0 | https://github.com/withoutboats/heck |
| [ident_case 1.0.1](ident_case-1.0.1/) | MIT/Apache-2.0 | https://github.com/TedDriggs/ident_case |
| [itoa 1.0.19](itoa-1.0.19/) | MIT OR Apache-2.0 | https://github.com/dtolnay/itoa |
| [libc 0.2.191](libc-0.2.191/) | MIT OR Apache-2.0 | https://github.com/rust-lang/libc |
| [memchr 2.8.3](memchr-2.8.3/) | Unlicense OR MIT | https://github.com/BurntSushi/memchr |
| [nom 8.0.0](nom-8.0.0/) | MIT | https://github.com/rust-bakery/nom |
| [once_cell 1.21.4](once_cell-1.21.4/) | MIT OR Apache-2.0 | https://github.com/matklad/once_cell |
| [portable-atomic 1.15.0](portable-atomic-1.15.0/) | Apache-2.0 OR MIT | https://github.com/taiki-e/portable-atomic |
| [proc-macro2 1.0.107](proc-macro2-1.0.107/) | MIT OR Apache-2.0 | https://github.com/dtolnay/proc-macro2 |
| [pyo3 0.30.1](pyo3-0.30.1/) | MIT OR Apache-2.0 | https://github.com/pyo3/pyo3 |
| [pyo3-build-config 0.30.1](pyo3-build-config-0.30.1/) | MIT OR Apache-2.0 | https://github.com/pyo3/pyo3 |
| [pyo3-ffi 0.30.1](pyo3-ffi-0.30.1/) | MIT OR Apache-2.0 | https://github.com/pyo3/pyo3 |
| [pyo3-macros 0.30.1](pyo3-macros-0.30.1/) | MIT OR Apache-2.0 | https://github.com/pyo3/pyo3 |
| [pyo3-macros-backend 0.30.1](pyo3-macros-backend-0.30.1/) | MIT OR Apache-2.0 | https://github.com/pyo3/pyo3 |
| [quote 1.0.47](quote-1.0.47/) | MIT OR Apache-2.0 | https://github.com/dtolnay/quote |
| [serde 1.0.229](serde-1.0.229/) | MIT OR Apache-2.0 | https://github.com/serde-rs/serde |
| [serde_core 1.0.229](serde_core-1.0.229/) | MIT OR Apache-2.0 | https://github.com/serde-rs/serde |
| [serde_derive 1.0.229](serde_derive-1.0.229/) | MIT OR Apache-2.0 | https://github.com/serde-rs/serde |
| [serde_json 1.0.154](serde_json-1.0.154/) | MIT OR Apache-2.0 | https://github.com/serde-rs/json |
| [syn 2.0.119](syn-2.0.119/) | MIT OR Apache-2.0 | https://github.com/dtolnay/syn |
| [syn 3.0.10](syn-3.0.10/) | MIT OR Apache-2.0 | https://github.com/dtolnay/syn |
| [target-lexicon 0.13.6](target-lexicon-0.13.6/) | Apache-2.0 WITH LLVM-exception | https://github.com/bytecodealliance/target-lexicon |
| [thiserror 2.0.20](thiserror-2.0.20/) | MIT OR Apache-2.0 | https://github.com/dtolnay/thiserror |
| [thiserror-impl 2.0.20](thiserror-impl-2.0.20/) | MIT OR Apache-2.0 | https://github.com/dtolnay/thiserror |
| [unicode-ident 1.0.27](unicode-ident-1.0.27/) | (MIT OR Apache-2.0) AND Unicode-3.0 | https://github.com/dtolnay/unicode-ident |
| [zmij 1.0.23](zmij-1.0.23/) | MIT | https://github.com/dtolnay/zmij |
