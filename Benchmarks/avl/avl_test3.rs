use ::libc;


extern "C" {
    fn printf(_: *const libc::c_char, _: ...) -> libc::c_int;
    fn malloc(_: libc::c_ulong) -> *mut libc::c_void;
    fn free(_: *mut libc::c_void);
}
#[derive(Copy, Clone)]
#[repr(C)]
pub struct Node {
    pub key: libc::c_int,
    pub left: *mut Node,
    pub right: *mut Node,
    pub height: libc::c_int,
}

// new node test
unsafe {
    let mut root = 0 as *mut Node;

    let mut node = malloc(std::mem::size_of::<Node>() as libc::c_ulong) as *mut Node;
    (*node).key = 8;
    let ref mut fresh0 = (*node).left;
    *fresh0 = 0 as *mut Node;
    let ref mut fresh1 = (*node).right;
    *fresh1 = 0 as *mut Node;
    (*node).height = 1 as libc::c_int;
}



