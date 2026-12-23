`harbour-tour.mp4` is a two second, 320 x 180 test pattern with a silent audio track. It was made with:

```sh
ffmpeg -f lavfi -i "testsrc2=size=320x180:rate=12:duration=2" -f lavfi -i "anullsrc=r=44100:cl=mono" -shortest \
  -c:v libx264 -profile:v baseline -pix_fmt yuv420p -crf 34 -c:a aac -b:a 32k \
  -metadata title="Harbour tour" -metadata artist="Tidewater Commons" -movflags +faststart harbour-tour.mp4
```

Every other file on the demo site is generated in `files.py`.
