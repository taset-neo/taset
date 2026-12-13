# Taset Neo install explainer (video)

`make_explainer.py` draws the whole video in code: 1920x1080, 30 fps, about 95 seconds, silent, with captions on
every scene. No stock images or system artwork; the windows are simplified mock-ups drawn by the script. Colours are
the dark palette of `../index.html`.

The output `taset-explainer.mp4` is not kept in git (`*.mp4` is ignored). Regenerate it:

```sh
python3 -m venv /tmp/explainer-venv            # any Python 3.11 or newer
/tmp/explainer-venv/bin/pip install pillow imageio-ffmpeg
/tmp/explainer-venv/bin/python make_explainer.py --out taset-explainer.mp4
```

Two packages are needed: `pillow` (drawing) and `imageio-ffmpeg` (it brings its own ffmpeg, so ffmpeg does not have
to be installed). Fonts are the macOS system fonts; if one is missing the script falls back to another. A full render
takes a few minutes.

## Editing

All wording and timing live in the `SCENES` list at the bottom of the script: one dict per scene with its duration,
captions as `(start second, text)`, and the name of its draw function. Times are seconds from the scene's start.

```sh
python make_explainer.py --list                         # scene numbers, ids, start times
python make_explainer.py --preview 6                    # render only scene 6 (writes preview-scene-6.mp4 here)
python make_explainer.py --preview 6 --out /tmp/a3.mp4
python make_explainer.py --frame 37 --png /tmp/still.png   # one still at second 37, no ffmpeg
```

The two answer lines in the last Terminal scene are examples that stand for "it finds it"; change them in `SCENES` if
the app's output changes.
