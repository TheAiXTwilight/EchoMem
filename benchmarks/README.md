# EchoMem Performance Benchmark

The benchmark compares EchoMem profiles and hardware using six metric groups:

1. end-to-end answer latency;
2. time to first streamed token;
3. peak total process memory and swap increase;
4. output tokens per second;
5. task success rate;
6. retrieval Recall@5.

## Private labelled cases

Edit `benchmarks/cases.json` before running the benchmark.

For every case:

- write a question that has a known answer in stored EchoMem memory;
- add one or more phrases under `expected_any`;
- set `enabled` to `true`.

A retrieval is counted as correct when at least one of the first five returned
sources contains at least one expected phrase, using case-insensitive matching.

Use at least five cases. Ten to twenty cases gives a more useful Recall@5
measurement.

Do not put passwords, secrets, account numbers, private keys, authentication
tokens, or highly sensitive personal text in the benchmark file.

The benchmark output must not copy source-memory contents. It should record
only:

- case ID;
- timings;
- memory values;
- success/failure;
- source count;
- Recall@5 hit or miss;
- content-free error categories.

## Hardware comparison

Run the same case file and workload settings on every target machine. Record:

- detected total RAM;
- selected EchoMem profile;
- operating system;
- CPU architecture;
- cold or warm run.

Do not compare machines using different questions or different expected labels.
