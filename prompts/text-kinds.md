# Four more questions for the helper model tests

A small helper model can guess the next tokens while the main model checks them. When several guesses are right, the main model can put several tokens into the reply in one step. How often that happens depends on what the model is writing.

The two English explanations stay in the table. These four questions each allow up to 256 tokens in the reply.

The words of the four questions were fixed on 2026-12-28, before any program was timed with them.

- `short-chat-from-text-gen256` gives visitors' notes for a museum and asks fourteen questions that can be answered from the notes.
- `short-chat-code-gen256` asks for a small Python module that manages library loans, with an example of use.
- `short-chat-sums-gen256` asks for the calculation and answer to each of ten arithmetic problems.
- `short-chat-japanese-gen256` asks for an explanation of on-device AI in Japanese. It is the one question that is not in English.

Google also gives speeds with speculative decoding by task (summarize text, code snippet, rewrite tone, free form) on [its page for Gemma 4 E2B](https://huggingface.co/litert-community/gemma-4-E2B-it-litert-lm).

The table shows the reply speed for each question. Run the two halves of a pair on the same device, one right after the other, to see what the helper does for that text. The words of a question stay fixed so that its runs can be compared over time. A change to the words gets a new task name.

## Questions that are left out

- Tool calls: each program writes the list of tools into the question in its own way, so the programs would read different texts.
- Changes to a given program: another question adds to the measuring time of every model.
- Facts picked out of a text: another question adds to the measuring time of every model.
