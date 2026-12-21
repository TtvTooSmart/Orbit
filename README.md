# Orbit

A small local chat app built with Python and vanilla JavaScript. This standalone edition uses Orbit 1.3.0-beta.11’s Quick Chat interface and streaming Ollama client.

## Try it

With Python 3.12 or newer, run the following command from the repository root.

```sh
python app.py --preview
```

Open the link printed in your terminal. Preview streams a fixed sample so you can try the interface without installing a model. Press **Ctrl+C** in the terminal to stop the server.

## Chat with a model

Start Ollama with a local text model installed, then run `python app.py`. Open the new link and select your model. Orbit uses the local Ollama service on port 11434. It checks the installed model list before sending each message.

Press **Enter** to send or **Shift+Enter** for a new line. **Stop** cancels a reply, including while the model is warming up. **Show all** reveals any text waiting to be displayed. **New chat** clears the conversation.

## How it works

- The Python server listens on loopback. It checks the browser origin and a random session token before accepting requests.
- The browser reads newline-delimited JSON as the model responds. It displays text at a comfortable pace and honors reduced motion preferences.
- The live rate estimates generation speed from stream events. The final rate uses the model’s token count and evaluation time when available.
- The tab sends up to three previous exchanges with each question. Orbit does not write a chat database.

The app uses the Python standard library and browser APIs. No package installation or JavaScript build step is required.

## Tests

Run `python -m unittest discover -s tests -v`. The tests use a local stand-in for Ollama to exercise streaming, cancellation, input validation and session checks.
