//! What the program of a PtahCAD board decides, without any hardware (ADR-035).
//!
//! The board is described by a text that the compiler writes from its `.ptah` file
//! ([`program`]). A computer talks to it by small checked frames ([`frame`], [`message`]).
//! [`brain`] turns goals into pulses and into packets for the servo buses, and stops what
//! must stop. [`chain`] makes the pulses of many servos come out of three wires. [`attitude`]
//! says where down is, [`talk`] what is said to the devices that are plugged in. Everything
//! here runs in the tests as it runs on the board.

#![cfg_attr(not(test), no_std)]

pub mod attitude;
pub mod brain;
pub mod bus;
pub mod chain;
pub mod frame;
pub mod message;
pub mod program;
pub mod talk;
