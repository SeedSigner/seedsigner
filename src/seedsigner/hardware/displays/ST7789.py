import spidev
import RPi.GPIO as GPIO
import time
import array
from dataclasses import dataclass

from seedsigner.hardware.displays.display_driver import BaseDisplayDriver



@dataclass
class ST7789(BaseDisplayDriver):
    """
    The original SeedSigner display driver.

    Note that self._width and self._height are provided by the parent DisplayDriver class
    and are set during instantiation via the DisplayDriverFactory.

    class for ST7789  240*240 1.3inch OLED displays.
    """
    def __post_init__(self):
        #Initialize DC RST pin
        self._dc = 22
        self._rst = 13
        self._bl = 18

        GPIO.setmode(GPIO.BOARD)
        GPIO.setwarnings(False)
        # Keep the panel dark until a complete frame has been transferred.
        GPIO.setup(self._bl, GPIO.OUT, initial=GPIO.LOW)
        GPIO.setup(self._dc, GPIO.OUT)
        GPIO.setup(self._rst, GPIO.OUT)
        self._backlight_on = False
        self._spi = None
        try:
            self._spi = spidev.SpiDev(0, 0)
            self._spi.max_speed_hz = 40000000
            self.init()
        except Exception:
            self.cleanup()
            raise


    """    Write register address and data     """
    def command(self, cmd):
        GPIO.output(self._dc, GPIO.LOW)
        self._spi.writebytes([cmd])

    def data(self, val):
        GPIO.output(self._dc, GPIO.HIGH)
        self._spi.writebytes([val])

    def init(self):
        """Initialize display"""    
        self.reset()

        self.command(0x36)
        self.data(0x70)                 #self.data(0x00)

        self.command(0x3A) 
        self.data(0x05)

        self.command(0xB2)
        self.data(0x0C)
        self.data(0x0C)
        self.data(0x00)
        self.data(0x33)
        self.data(0x33)

        self.command(0xB7)
        self.data(0x35) 

        self.command(0xBB)
        self.data(0x19)

        self.command(0xC0)
        self.data(0x2C)

        self.command(0xC2)
        self.data(0x01)

        self.command(0xC3)
        self.data(0x12)   

        self.command(0xC4)
        self.data(0x20)

        self.command(0xC6)
        self.data(0x0F) 

        self.command(0xD0)
        self.data(0xA4)
        self.data(0xA1)

        self.command(0xE0)
        self.data(0xD0)
        self.data(0x04)
        self.data(0x0D)
        self.data(0x11)
        self.data(0x13)
        self.data(0x2B)
        self.data(0x3F)
        self.data(0x54)
        self.data(0x4C)
        self.data(0x18)
        self.data(0x0D)
        self.data(0x0B)
        self.data(0x1F)
        self.data(0x23)

        self.command(0xE1)
        self.data(0xD0)
        self.data(0x04)
        self.data(0x0C)
        self.data(0x11)
        self.data(0x13)
        self.data(0x2C)
        self.data(0x3F)
        self.data(0x44)
        self.data(0x51)
        self.data(0x2F)
        self.data(0x1F)
        self.data(0x1F)
        self.data(0x20)
        self.data(0x23)
        
        self.command(0x21)  # inversion ON; 0x20 = inversion OFF

        self.command(0x11)
        # Allow the controller to leave sleep mode before writing pixels.
        time.sleep(0.12)
        self.command(0x29)

    def reset(self):
        """Reset the display"""
        GPIO.output(self._rst,GPIO.HIGH)
        time.sleep(0.01)
        GPIO.output(self._rst,GPIO.LOW)
        time.sleep(0.01)
        GPIO.output(self._rst,GPIO.HIGH)
        time.sleep(0.01)
        
    def SetWindows(self, Xstart, Ystart, Xend, Yend):
        #set the X coordinates
        self.command(0x2A)
        self.data(0x00)               #Set the horizontal starting point to the high octet
        self.data(Xstart & 0xff)      #Set the horizontal starting point to the low octet
        self.data(0x00)               #Set the horizontal end to the high octet
        self.data((Xend - 1) & 0xff) #Set the horizontal end to the low octet 
        
        #set the Y coordinates
        self.command(0x2B)
        self.data(0x00)
        self.data((Ystart & 0xff))
        self.data(0x00)
        self.data((Yend - 1) & 0xff )

        self.command(0x2C)    
    
    def show_image(self,Image,Xstart,Ystart):
        """Set buffer to value of Python Imaging Library image."""
        """Write display buffer to physical display"""
        imwidth, imheight = Image.size
        if imwidth != self.width or imheight != self.height:
            raise ValueError('Image must be same dimensions as display \
                ({0}x{1}).' .format(self.width, self.height))
        # convert 24-bit RGB-8:8:8 to gBRG-3:5:5:3; then per-pixel byteswap to 16-bit RGB-5:6:5
        arr = array.array("H", Image.convert("BGR;16").tobytes())
        arr.byteswap()
        pix = arr.tobytes()
        self.show_rgb565(pix)

    def show_rgb565(self, pixels):
        """Write a full preformatted RGB565 frame; expose it only after success."""
        if len(pixels) != self.width * self.height * 2:
            raise ValueError("RGB565 frame has incorrect length")
        self.SetWindows(0, 0, self.width, self.height)
        GPIO.output(self._dc, GPIO.HIGH)
        self._spi.writebytes2(pixels)
        if not self._backlight_on:
            GPIO.output(self._bl, GPIO.HIGH)
            self._backlight_on = True

    def cleanup(self):
        # Do not clean up unrelated input pins or other GPIO resources.
        GPIO.output(self._bl, GPIO.LOW)
        self._backlight_on = False
        if self._spi is not None:
            self._spi.close()
            self._spi = None	
        
    def clear(self):
        """Clear contents of image buffer"""
        _buffer = [0xff]*(self.width * self.height * 2)
        self.show_rgb565(bytes(_buffer))

    def invert(self, enabled: bool = True):
        """Invert how the display interprets colors"""
        self.command(0x21 if enabled else 0x20)
