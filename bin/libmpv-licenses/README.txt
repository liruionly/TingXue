libmpv r27 for windows-x86_64: LGPL-3.0-or-later

This build of libmpv is LGPL, version 3 or later (the LGPLv3 is a set of
permissions on top of the GPLv3, so both texts are here). It lets an app
link the library whatever its own license, on its conditions, among them:
ship these texts, say that the app uses libmpv and that libmpv is under
the LGPL, provide the source of this library (see Source below), and let
the user replace it with one built from modified source. libmpv is a
separate dynamic library or module on every platform. The texts are the terms.

Components, and the license files of each one in the directory of its name:
  libmpv-scripts the build scripts and the patches of this repo: LICENSE (BSD-3-Clause),
                 NOTICE (its files under the LGPL, MIT and MPL-2.0), LICENSE.LGPL-2.1;
                 what a patch changes in mpv or FFmpeg is under their license
  mpv            mpv-0.42.0: LICENSE.LGPL, Copyright
  ffmpeg         ffmpeg-9.0.2: COPYING.LGPLv3, COPYING.GPLv3, LICENSE.md
  openssl        openssl-4.1.0: LICENSE.txt
  libplacebo     libplacebo-git: LICENSE
  libxml2        libxml2-2.15.4: Copyright
  zlib           zlib-1.4: LICENSE
  bzip2          bzip2-1.0.8: LICENSE
  xz             xz-5.8.4: COPYING, COPYING.0BSD, COPYING.GPLv2, COPYING.GPLv3, COPYING.LGPLv2.1
  speexdsp       speexdsp-SpeexDSP-1.2.1: COPYING
  winpthreads    mingw-w64 winpthreads of the toolchain: COPYING
  mingw-w64-crt  mingw-w64 runtime (CRT) of the toolchain: COPYING.MinGW-w64-runtime.txt
  libsmb2        libsmb2: COPYING, LICENCE-LGPL-2.1.txt
  mozilla-ca     the Mozilla CA bundle (MPL-2.0)

Source: https://github.com/ales-drnz/libmpv-scripts at commit 49d1845eb1e135ab0650b561d79b00c7d445e105
builds this library from the upstream sources below, pinned by SHA-256 (tarballs)
or commit (git tags) in scripts/shared/_sources.sha256, with the patches under
patches/ of that commit:
  bcfebbfa2b65a6d88dc97ea18117831072373e38b5785a2afb874ed4df5070dd  https://github.com/mpv-player/mpv/archive/refs/tags/v0.42.0.tar.gz
  8c3850283eb25fa026482078a04051e0be17347b09ef81a0849bec15a96e002e  https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz
  50c17baf54cb008f6ce42d50deb4b28050a1aad711636cabd4b241c7e90cc2fd  https://github.com/openssl/openssl/releases/download/openssl-4.1.0/openssl-4.1.0.tar.gz
  275f7dea27924cdd34ab2e6c20e448b6bc4fab65  https://code.videolan.org/videolan/libplacebo.git#v7.387.0
  98087fd181d9070724f3fbc65c7377db03038eb92bd882374daff44940138821  https://download.gnome.org/sources/libxml2/2.15/libxml2-2.15.4.tar.xz
  02dd159783677a749c04adbdd02b55b8a2bcc7e054f51b76b549199a916ad584  https://github.com/madler/zlib/releases/download/v1.4/zlib-1.4.tar.gz
  ab5a03176ee106d3f0fa90e381da478ddae405918153cca248e682cd0c4a2269  https://sourceware.org/pub/bzip2/bzip2-1.0.8.tar.gz
  0014c7886930454fe8bd4228665b51af55eeae560ea135c9c4cd33f55b2591d9  https://github.com/tukaani-project/xz/releases/download/v5.8.4/xz-5.8.4.tar.gz
  d17ca363654556a4ff1d02cc13d9eb1fc5a8642c90b40bd54ce266c3807b91a7  https://github.com/xiph/speexdsp/archive/refs/tags/SpeexDSP-1.2.1.tar.gz
  b9444620ba7f26ed216a663bf2282a9427e36c36  https://github.com/sahlberg/libsmb2.git#v6.0.0
