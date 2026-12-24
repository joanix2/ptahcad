//! The cable to the computer: a serial port on the USB, which carries the frames.

use core::mem::MaybeUninit;

use ptahcad_core::brain::Brain;
use ptahcad_core::frame::{Deframer, ON_WIRE, encode};
use usb_device::bus::UsbBusAllocator;
use usb_device::device::{StringDescriptors, UsbDevice, UsbDeviceBuilder, UsbVidPid};
use usbd_serial::{SerialPort, USB_CLASS_CDC};

use crate::chip::{self, Usb};

/// The port, and the frames that go through it.
pub struct Link {
    device: UsbDevice<'static, Usb>,
    port: SerialPort<'static, Usb>,
    heard: Deframer,
    out: [u8; ON_WIRE],
    said: usize,
    len: usize,
}

impl Link {
    /// Appears on the USB under the name of the board.
    pub fn new(name: &'static str) -> Self {
        static mut BUS: MaybeUninit<UsbBusAllocator<Usb>> = MaybeUninit::uninit();
        static mut NUMBER: heapless::String<24> = heapless::String::new();
        let (bus, number) = (&raw mut BUS, &raw mut NUMBER);
        // SAFETY: called once, before anything looks at them.
        let (bus, number) = unsafe { (&*(*bus).write(chip::usb()), &mut *number) };
        chip::number(number);
        let port = SerialPort::new(bus);
        let words = StringDescriptors::default()
            .manufacturer("PtahCAD")
            .product(name)
            .serial_number(number);
        // The number that Objective Development shares for serial ports.
        let device = UsbDeviceBuilder::new(bus, UsbVidPid(0x16C0, 0x27DD))
            .device_class(USB_CLASS_CDC)
            .strings(&[words])
            .and_then(|b| b.max_packet_size_0(64))
            .expect("one language, and a size that exists")
            .build();
        Self {
            device,
            port,
            heard: Deframer::new(),
            out: [0; ON_WIRE],
            said: 0,
            len: 0,
        }
    }

    /// To be called as often as possible: takes what the computer says, and says the rest.
    pub fn poll(&mut self, brain: &mut Brain<'_>) {
        if self.device.poll(&mut [&mut self.port]) {
            let mut bytes = [0; 64];
            while let Ok(n @ 1..) = self.port.read(&mut bytes) {
                for &b in &bytes[..n] {
                    if let Some(payload) = self.heard.push(b) {
                        brain.receive(payload);
                    }
                }
                brain.set_lost(self.heard.lost);
            }
        }
        if !self.port.dtr() {
            (self.said, self.len) = (0, 0); // nobody listens
            return;
        }
        if self.said == self.len
            && let Some(payload) = brain.next_payload()
        {
            self.said = 0;
            self.len = encode(payload.payload(), &mut self.out).unwrap_or(0);
        }
        while self.said < self.len {
            match self.port.write(&self.out[self.said..self.len]) {
                Ok(n) => self.said += n,
                Err(_) => break,
            }
        }
        let _ = self.port.flush();
    }
}
