# Learning Log

## Configuration

The Django signing key must be supplied through `DJANGO_SECRET_KEY`. Generate a
new key with:

```powershell
python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"
```

Set `DJANGO_DEBUG=true` only for local development. It defaults to `false`.
`DJANGO_ALLOWED_HOSTS` accepts a comma-separated list and defaults to
`localhost,127.0.0.1,[::1]`.

For a local PowerShell session:

```powershell
$env:DJANGO_SECRET_KEY = "paste-a-newly-generated-key-here"
$env:DJANGO_DEBUG = "true"
python manage.py runserver
```

Use a new, private key in each deployment environment. Rotate the key that was
previously present in the repository; removing it from the current source does
not remove it from repository history.

## Tests

```powershell
$env:DJANGO_SECRET_KEY = "test-only-secret-key"
python manage.py test
```

## QR Code to live site
<img width="250" height="250" alt="image" src="https://github.com/user-attachments/assets/894855e0-4f0c-4307-997c-92adb60f8d8b" />


## Learn more

https://sites.google.com/view/learning-log-launcher

## Thanks

The developer will like to thank:

Python Crash Course 3rd Edition (Eric Matthes)

Google

And all the tools involved in <developing> this project.

15.12.2026: 4.59 p.m.: 50 commit to GitHub milestone reached.


### Artificial Intellgence Disclamer:

Learning Log does not host or train in-house AI models. When enabled, a request routes to an external model, sends `BASE_SYSTEM_PROMPT along with your prompt and entry payload, polls/streams telemetry and thinking stages, and returns the result.