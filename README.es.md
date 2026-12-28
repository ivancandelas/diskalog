# Diskalog

*[English](README.md)*

Cataloga discos (USB, externos, CD/DVD, carpetas, unidades de red) para explorarlos y buscar en
ellos aunque estén desconectados. Continúa la idea de GTKtalog (1999–2005) con Python, GTK 4,
libadwaita y SQLite.

![Contenido de un disco](docs/browse.png)

## Instalar

Descargue el AppImage (se ejecuta sin instalar) o el Flatpak de la
[última versión](https://github.com/ivancandelas/diskalog/releases/latest).

### Desde el código

Requiere Python 3.12, PyGObject, GTK 4.14 y libadwaita 1.5 o posteriores. En Ubuntu 24.04:

    sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1

Opcionales, para los detalles y miniaturas y para más tipos de comprimidos (si falta alguno, solo
se pierde esa función):

    sudo apt install python3-pil python3-mutagen gir1.2-gst-plugins-base-1.0 \
        gstreamer1.0-libav gir1.2-poppler-0.18 python3-gi-cairo libarchive13t64

    ./diskalog-run   # ejecutar sin instalar (o: make run)
    make install      # instalar en ~/.local (PREFIX=... para otro lugar)
    make uninstall

El catálogo se guarda solo. El primero se crea en `~/.local/share/diskalog/`; con el menú se
pueden crear y abrir otros archivos `.diskalog`, que son bases de datos SQLite.

## Qué se lee de cada disco

Se elige al añadirlo o actualizarlo:

- **Comprimidos:** contenido de zip, tar, 7z, rar, cab, deb, rpm e iso.
- **Detalles:** medidas, fecha y cámara de las fotos; autor, título, álbum y duración de la música;
  duración, medidas y formato de los videos; páginas, título y autor de los PDF. Se pueden buscar.
- **Miniaturas** de fotos, videos y PDF.
- **Huellas:** permiten a *Buscar duplicados* comparar el contenido. De los archivos de más de
  768 kB solo se leen el principio, el centro y el final, así que la coincidencia es casi segura
  pero no una prueba: compare los archivos antes de borrar algo importante.

Al actualizar un disco se conserva lo ya leído de los archivos que no cambiaron.

## Catálogos antiguos

*Importar catálogo antiguo* lee los formatos 4.0 (GTKtalog 0.10.1 a 1.0.4) y 3 (0.1) y añade sus discos al
catálogo abierto, sin modificar el archivo original. Los formatos anteriores no son
compatibles.

## Desarrollo

    make check          # pruebas del núcleo y de la interfaz (requiere xvfb y dbus-run-session)
    make translations   # actualizar po/ y compilar las traducciones

    make flatpak        # dist/*.flatpak (requiere el entorno org.gnome.Platform//49)
    make appimage       # dist/*.AppImage (requiere docker)
    make release VERSION=1.2.3   # versión, commit y etiqueta; al subir la etiqueta se publica

- `diskalog/catalog.py`: base de datos y búsqueda. `scanner.py` y `archives.py`: lectura de discos.
- `probe.py`: detalles y miniaturas, en un proceso aparte por si un archivo dañado lo bloquea.
- `legacy.py`: importador. `export.py`: CSV y HTML. `ui/`: interfaz.
- `tests/data/original-*.catalog` se generaron con el código de guardado original de cada versión.

## Autoría y licencia

Diskalog es obra de [Ivan Candelas](https://github.com/ivancandelas), basada en el
[GTKtalog original](https://www.nongnu.org/gtktalog/) de Mathieu Villegas e Yves Mettier. Está
escrita desde cero: del original toma la idea y la lectura de sus catálogos.

Licencia: GPL 2 o posterior (ver `COPYING`).
