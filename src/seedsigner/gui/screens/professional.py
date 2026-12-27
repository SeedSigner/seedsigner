"""Fullscreen home and compact list navigation for 240x240 displays."""
from dataclasses import dataclass
from gettext import gettext as _
from functools import lru_cache
from types import SimpleNamespace
import time

from PIL import Image, ImageDraw
from seedsigner.gui.components import Fonts, GUIConstants, load_image
from seedsigner.gui.screens.screen import BaseScreen, ButtonOptionWithoutTranslation, RET_CODE__BACK_BUTTON, RET_CODE__POWER_BUTTON
from seedsigner.hardware.buttons import HardwareButtonsConstants as Keys

BG = "#090b0d"
GOLD = "#ffae42"
WHITE = "#f7f7f7"

def font(size, name=None):
    return Fonts.get_font(name or GUIConstants.get_button_font_name(), size)

def fit_text(draw, text, max_width, size, name=None, minimum=12):
    for n in range(size, minimum - 1, -1):
        f = font(n, name)
        if draw.textbbox((0,0), text, font=f)[2] <= max_width:
            return f
    return font(minimum, name)

def center_text(draw, xy, text, f, color):
    x,y=xy
    l,t,r,b=draw.textbbox((0,0),text,font=f)
    draw.text((int(x-(r+l)/2),int(y-(b+t)/2)),text,font=f,fill=color)

def wrap_label(draw, label, width, max_size=24, max_lines=2, name=None):
    # Wrap instead of truncating. For very long labels, reduce size as needed.
    # Prefer a single readable line; wrap at full size if it would need to be tiny.
    for size in range(max_size, 21, -1):
        f=font(size,name)
        if draw.textbbox((0,0),label,font=f)[2]<=width:return f,[label]
    for size in range(max_size, 9, -1):
        f=font(size,name)
        def fits(s): return draw.textbbox((0,0),s,font=f)[2] <= width
        lines=[]; line=""
        for word in label.split():
            if line and fits(line+" "+word): line+=" "+word
            else:
                if line: lines.append(line)
                line=word
                while line and not fits(line):
                    split=1
                    while split<len(line) and fits(line[:split+1]):split+=1
                    lines.append(line[:split]);line=line[split:]
        if line:lines.append(line)
        if not lines:lines=[""]
        if len(lines)<=max_lines:return f,lines
    # Last-resort lossless wrapping is handled by the original screen for exotic labels.
    return None,None

@lru_cache(maxsize=5)
def quad_background(index):
    return load_image("professional_quad_%d.png" % index)


def home_frame(index, labels, version=None, size=(240,240)):
    # Only the approved fullscreen artwork; labels stay localizable.
    im=quad_background(index).copy()
    d=ImageDraw.Draw(im)
    for j,label in enumerate(labels[:4]):
        x=54 if j==0 else (57 if j==2 else 183)
        y=95 if j<2 else 220
        width=96 if j==0 else 106
        name=GUIConstants.get_button_font_name()
        f=fit_text(d,label,width,16 if j==0 else 17,name,9)
        if d.textlength(label,font=f)>width:
            # Very long locales get a compact, lossless two-line label.
            f,lines=wrap_label(d,label,80 if j==0 else width,max_size=12,max_lines=2,name=name)
            if f is None:
                # A rare overlong translation must never draw into another tile.
                f=font(9,name); compact=label
                while compact and d.textlength(compact+"…",font=f)>width:compact=compact[:-1]
                lines=[compact+"…"]
            for k,line in enumerate(lines):
                center_text(d,(x,y+(k-(len(lines)-1)/2)*11),line,f,"#ffcb84" if j==index else "#f1f3f5")
        else:
            center_text(d,(x,y),label,f,"#ffcb84" if j==index else "#f1f3f5")
    return im if size==(240,240) else im.resize(size,Image.Resampling.LANCZOS)


def list_frame(title, labels, colors, selected, offset, size=(240,240)):
    # 36px header, no footer; 4 full-width 51px rows.
    w,h=size
    im=Image.new("RGB",(240,240),BG);d=ImageDraw.Draw(im)
    d.line([(19,10),(10,18),(19,26)],fill=GOLD,width=3)
    title_font=fit_text(d,title,202,25)
    d.text((32,18),title,font=title_font,fill=GOLD,anchor="lm")
    for slot,i in enumerate(range(offset,min(offset+4,len(labels)))):
        y=36+slot*51; active=i==selected
        if active:
            d.rectangle((0,y,239,y+50),fill="#1a1711")
            d.rounded_rectangle((3,y+8,6,y+42),radius=2,fill=GOLD)
        color=colors[i] or (GOLD if active else WHITE)
        f,lines=wrap_label(d,labels[i],214)
        if f is None: raise ValueError("Menu label does not fit")
        line_height=24 if len(lines)==2 else 30
        for line_num,line in enumerate(lines):
            d.text((13,y+25+(line_num-(len(lines)-1)/2)*line_height),line,font=f,fill=color,anchor="lm")
    if len(labels)>4:
        start=36+round(204*offset/len(labels)); end=36+round(204*min(offset+4,len(labels))/len(labels))-1
        d.rectangle((237,36,239,239),fill="#242424")
        d.rectangle((237,start,239,end),fill=GOLD)
    return im if size==(240,240) else im.resize(size,Image.Resampling.LANCZOS)

def released(hw):
    # Do not let a held click immediately activate the next screen.
    deadline=time.monotonic()+2
    while hw.has_any_input():
        if time.monotonic()>=deadline:return False
        time.sleep(0.01)
    return True

def label_for(option):
    return option.button_label if isinstance(option,ButtonOptionWithoutTranslation) else _(option.button_label)

@dataclass
class ProfessionalMainMenuScreen(BaseScreen):
    title: str = "SeedSigner"
    button_data: list = None
    selected_button: int = 0
    last_selection = 0

    def __post_init__(self):
        super().__post_init__()
        self.labels=[label_for(x) for x in self.button_data]
        # Keep the original label translation for non-English interfaces.
        if self.labels[0]=="Scan":self.labels[0]="Scan QR"
        # Remember a normal tile only; never refocus power on return.
        self.selected_button=max(0,min(3,type(self).last_selection))
        self.last_tile=self.selected_button
        self.frames=[home_frame(i,self.labels,None,(self.canvas_width,self.canvas_height)) for i in range(5)]

    def _render(self):
        self.canvas.paste(self.frames[self.selected_button])

    def _run(self):
        last_move=0
        directions=(Keys.KEY_LEFT,Keys.KEY_RIGHT,Keys.KEY_UP,Keys.KEY_DOWN)
        confirmations=(Keys.KEY_PRESS,Keys.KEY1,Keys.KEY3)
        while True:
            key=self.hw_inputs.wait_for(Keys.ALL_KEYS)
            previous=self.selected_button
            if key==Keys.KEY2 or key in confirmations:
                # Finish the physical press before navigating, then debounce release.
                # A held middle button must never fall through into the power options.
                if not released(self.hw_inputs):continue
                time.sleep(0.06)
                if self.hw_inputs.has_any_input():continue
                type(self).last_selection=previous
                if key==Keys.KEY2:
                    # Dedicated middle side key goes directly to PowerOptionsView.
                    # Never reboot/shut down here; the existing options screen decides.
                    with self.renderer.lock:
                        self.canvas.paste(self.frames[4])
                        self.renderer.show_image()
                    return RET_CODE__POWER_BUTTON
                # Explicit OK mapping, top/bottom side keys and joystick click only.
                return previous
            elif key in directions:
                now=time.monotonic()
                if now-last_move<0.10:
                    time.sleep(0.02);continue
                last_move=now
                row,col=divmod(previous,2)
                if key==Keys.KEY_LEFT:col=0
                elif key==Keys.KEY_RIGHT:col=1
                elif key==Keys.KEY_UP:row=0
                else:row=1
                self.selected_button=2*row+col
                self.last_tile=self.selected_button
            else:
                continue
            if self.selected_button!=previous:
                with self.renderer.lock:
                    self._render(); self.renderer.show_image()

@dataclass
class ProfessionalListScreen(BaseScreen):
    title: str = ""
    button_data: list = None
    selected_button: int = 0
    is_button_text_centered: bool = False
    is_bottom_list: bool = False
    show_back_button: bool = True
    scroll_y_initial_offset: int = 0
    display_labels: list = None

    def __post_init__(self):
        super().__post_init__()
        self.labels=self.display_labels or [label_for(x) for x in self.button_data]
        short={"Enter 12-word seed":"Enter 12 words","Enter 24-word seed":"Enter 24 words"}
        self.labels=[short.get(label,label) for label in self.labels]
        self.colors=[x.button_label_color for x in self.button_data]
        self.selected_button=max(0,min(self.selected_button,len(self.labels)-1))
        self.offset=max(0,min((self.scroll_y_initial_offset or 0)//51,max(0,len(self.labels)-4)))
        self._ensure_visible()
        # SettingsMenuView reads this value to restore its previous position.
        self.buttons=[SimpleNamespace(scroll_y=self.offset*51)]
        # Long localized labels fall back to original scrollable menu rather than clip.
        d=ImageDraw.Draw(Image.new("RGB",(240,240)))
        self.fallback=any(wrap_label(d,label,214)[0] is None for label in self.labels)

    def display(self):
        if self.fallback:
            from seedsigner.gui.screens.screen import ButtonListScreen
            screen=ButtonListScreen(title=self.title,button_data=self.button_data,
                selected_button=self.selected_button,show_back_button=self.show_back_button,
                is_button_text_centered=self.is_button_text_centered)
            result=screen.display()
            self.buttons[0].scroll_y=0
            return result
        return super().display()

    def _ensure_visible(self):
        if self.selected_button<self.offset:self.offset=self.selected_button
        elif self.selected_button>=self.offset+4:self.offset=self.selected_button-3

    def _render(self):
        self.canvas.paste(list_frame(self.title,self.labels,self.colors,self.selected_button,self.offset,
                          (self.canvas_width,self.canvas_height)))

    def _run(self):
        last_move=0
        while True:
            key=self.hw_inputs.wait_for(Keys.ALL_KEYS)
            if key==Keys.KEY_LEFT and self.show_back_button:
                if released(self.hw_inputs):return RET_CODE__BACK_BUTTON
                continue
            if key in Keys.KEYS__ANYCLICK:
                if released(self.hw_inputs):return self.selected_button
                continue
            # Right does not activate a submenu choice; physical click only.
            if key not in (Keys.KEY_UP,Keys.KEY_DOWN):continue
            now=time.monotonic()
            if now-last_move<0.10:
                time.sleep(0.02);continue
            last_move=now
            self.selected_button=(self.selected_button+(-1 if key==Keys.KEY_UP else 1))%len(self.labels)
            self._ensure_visible()
            self.buttons[0].scroll_y=self.offset*51
            with self.renderer.lock:
                self._render();self.renderer.show_image()
