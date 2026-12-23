# Where one run's memory goes

A model needs 3 GB. Is that the load, the prompt or the reply? `./bench memory` answers it for one stored run. It reads
files only: no device, no network.

```bash
./bench memory results/raw/2026-12-23-dashboard-v1-s26-ddp-m1q-36-android/app-path-android/litert-lm-cpu_litert-community_Qwen3-4B_short-chat_2026-12-22T22-47-28_run1.json
```

```
  part                          time  start  highest    end
  load                  0.0 to 7.9 s    561      921    505
  prompt                7.9 to 9.8 s  1,938    2,811  2,803
  reply                9.8 to 15.3 s  3,107    3,122  3,115
  second prompt turn  15.3 to 16.5 s  3,118    3,126  3,122

  MB
   3,125 |                  #############
   2,735 |                ###############
   2,344 |               ################
   1,953 |              #################
   1,563 |              #################
   1,172 |              #################
     781 |        #     #################
     391 |###############################
       0 +-------------------------------
          LLLLLLLLLLLLLLPPPPRRRRRRRRRRSSS
          L load, P prompt, R reply, S second prompt turn
          one column = 0.5 s

The highest value is 3,126 MB. The run first came within 2 % of it in the prompt or in the reply: it rose between two reads, and they do not say in which of these.
After the reply the engine read 2 more tokens: its log has a second prompt turn. The record's speeds leave it out.
```

Here it is not the load: when that ended, the process held 505 MB. Reading the prompt brought it to 2.8 GB, and the reply began
at 3.1 GB. Other runs differ. This one of llama.cpp on the same kind of phone, on its GPU, has it all when the load ends:

```bash
./bench memory results/raw/2026-11-20-dashboard-v1-s26-npu-android/app-path-android/llama.cpp-gpu_unsloth_gemma-4-E4B-it-GGUF_short-chat_2026-11-19T21-59-33.404549_run1.json
```

```
  part              time  start  highest    end
  load     0.0 to 11.5 s    172    2,637  2,635
  prompt  11.5 to 12.0 s  2,635    2,639  2,635
  reply   12.0 to 19.9 s  2,639    2,639  2,380
```

A MB is 2^20 bytes here, as in every record.

## Which run

- A record file: `results/raw/<campaign>/…/<run>.json`. For your own runs, take the file from the folder `./bench compare` or `./bench cloud-week` names.
- A `.jsonl` file holds several records. `file.jsonl:3` is its third one, `file.jsonl` its first, which is the one with the load.
- Or the words of a row: `./bench memory "Galaxy S26 llama.cpp-gpu gemma-4-E4B short-chat"`. The newest run of it is taken. When the
  words fit more than one row, the command lists the rows.

## What the records hold

| Platform | In the record or its log | What comes out |
|---|---|---|
| Android | the process's memory every half second, in the log beside the record | all three parts; for llama.cpp on the CPU one part, because its log gives two speeds and no time |
| Linux | the same, with the time of each read, in the record (records made before this command have none) | all three parts |
| Mac, iPhone | single values: before the load, after it, the highest until the end of the reply, after the reply | the load apart from the rest; the prompt and the reply together |
| Windows | the highest value of the whole run | that value |

Where a record holds less than the three parts, the command says so.

**Android.** The reads carry no time. The first one comes 1 s after the launch, and the record says how long the launch took, so
the time from one read to the next is known (0.5 to 0.6 s). The parts come from the times the engine printed. So the edge between two parts can be off by
about one read, and a prompt of a tenth of a second has no read of its own. A peak between two reads is not lost: the kernel
keeps the highest value (VmHWM), and it is read each time.

**Linux.** `scripts/run_linux_cpu.py` reads two lines of `/proc/<pid>/status` twice a second while the engine runs. It starts no
second process. One read takes 0.1 ms of one processor thread. A record grows by 3 KB for each minute of its run.

## Which memory it is

- **Android and Linux:** what the engine's process holds in RAM (VmRSS). On a GPU or an NPU a part of the model's memory is missing from it,
  and how much depends on the phone ([android.md](../methodology/android.md), "GPU memory and VmRSS").
- **Mac and iPhone:** what the system charges the process with (`phys_footprint`). A model file that is mapped is not in it. For
  a Mac record the command adds the highest total with the mapped file ([memory.md](../methodology/memory.md)).
- So compare one engine with itself, or two engines on one phone's CPU. Between platforms these numbers do not compare.
